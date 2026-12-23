"""Exercise the installed ACP transport in a fresh, offline stdio subprocess."""

import asyncio
import json
from dataclasses import replace
import os
import sys
from unittest import TestCase
from unittest.mock import patch

from backend.research_agent_acp import ACPResearchModel, _decode_json, run_session
from backend.research_claude import ClaudeError, _reported_usage, analyze
from backend.research_models import AgentModelCall
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG, NOW, PACKET, result


ADAPTER = r"""
import json, os, sys, time
reply = json.loads(sys.argv[1])
scenario = sys.argv[2]
def send(response):
    print(json.dumps(dict(jsonrpc="2.0", **response)), flush=True)
def update(**payload):
    send(dict(method="session/update", params=dict(sessionId="session", update=payload)))
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    name = request["method"]
    if name == "initialize":
        if scenario == "rpc":
            send(dict(id=request["id"], error=dict(code=-32603,message="NEVER_SAVE")))
            continue
        if scenario == "timeout":
            time.sleep(10)
        answer = {"protocolVersion": 2 if scenario == "bad_version" else 1, "agentCapabilities": {}}
        if scenario in ("cap_override", "cap_append", "cap_public"):
            prompt = {} if scenario == "cap_append" else {"mode": {"override": {}}}
            answer["agentCapabilities"]["sessionCapabilities"] = {"systemPrompt": prompt}
    elif name == "session/new":
        assert os.path.samefile(os.getcwd(), os.environ["HOME"])
        assert "OPENAI_API_KEY" not in os.environ and "OTHER_PRIVATE" not in os.environ
        if scenario != "empty_gateway":
            assert os.environ["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:18081"
        params = request["params"]
        assert not params.get("mcpServers")
        options = params["_meta"]["claudeCode"]["options"]
        assert options["tools"] == [] and options["strictMcpConfig"]
        assert not options.get("allowedTools")
        assert options["settingSources"] == [] and not options["persistSession"]
        assert not options["allowDangerouslySkipPermissions"]
        if scenario in ("cap_append", "cap_override", "legacy", "empty_gateway", "cap_public"):
            if scenario != "empty_gateway":
                assert options["model"] == "local/chosen"
                for variable in ["MODEL", "DEFAULT_HAIKU_MODEL", "DEFAULT_OPUS_MODEL", "DEFAULT_SONNET_MODEL"]:
                    assert os.environ["ANTHROPIC_" + variable] == options["model"]
            else:
                assert "model" not in options and "ANTHROPIC_AUTH_TOKEN" not in os.environ
            if scenario in ("legacy", "empty_gateway"):
                assert "systemPrompt" not in params
                assert params["_meta"]["systemPrompt"].startswith("instructions")
            else:
                assert "systemPrompt" not in params["_meta"]
                prompt = params["systemPrompt"]
                assert prompt["mode"] == ("override" if scenario == "cap_override" else "append")
                assert prompt["content"][0]["text"].startswith("instructions")
            scenario = "ok"
        else:
            prompt = params["_meta"]["systemPrompt"]
            assert isinstance(prompt, str) or "append" in prompt
        if scenario == "bad_version":
            raise RuntimeError("session opened on unknown protocol")
        answer = {"sessionId":"session", "configOptions":[dict(
            id="model", name="Model", category="model", type="select", currentValue="local/fixture",
            options=[{"value":"local/fixture","name":"fixture"}],
        )] if scenario != "unknown" else []}
    elif name == "session/prompt":
        update(sessionUpdate="agent_thought_chunk", content={"type":"text", "text":"NEVER_SAVE"})
        update(sessionUpdate="usage_update", size=4000, used=300, cost={"amount":0.004,"currency":"USD"})
        if scenario == "agent":
            payload = json.loads(request["params"]["prompt"][0]["text"].split("当前回合输入如下：", 1)[1])
            reply = reply[2 if payload.get("draft") else 1 if payload["toolResults"] else 0]
            scenario = "ok"
        text = json.dumps(reply)
        for value in (text[:10], text[10:]):
            update(sessionUpdate="agent_message_chunk", content={"type":"text","text":value})
        quota = None
        if scenario.startswith("quota"):
            rows = [{"model": "local/reported", "token_count": {"inputTokens": 1000}}]
            if scenario == "quota_multiple":
                rows.append({"model": "auxiliary"})
            if scenario == "quota_invalid":
                rows = [{"model": ["invalid"]}]
            quota = {"model_usage": rows}
            scenario = "ok"
        answer = {"stopReason":"end_turn" if scenario in ("ok","unknown") else scenario,
                  "usage":dict(inputTokens=40, outputTokens=11, totalTokens=51, cachedReadTokens=7),
                  "_meta":{"hidden":"NEVER_SAVE","quota":quota}}
    else:
        send(dict(id=request["id"], error=dict(code=-32601,message="unavailable")))
        continue
    send(dict(id=request["id"], result=answer))
"""

GATEWAY = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:18081", "OTHER_PRIVATE": "must-not-be-forwarded"}


def adapter_args(scenario):
    return ("-I", "-c", ADAPTER, json.dumps(result()["structured_output"]), scenario)


class ACPTransportTest(TestCase):
    def invoke(self, scenario, timeout=4):
        return run_session(sys.executable, adapter_args(scenario), "question", "instructions", "{}", None,
                           with_tools=False, timeout=timeout, provider_env=GATEWAY)

    def test_negotiates_prompt_mode_and_disables_unrequested_tools_in_every_session(self):
        env = {**GATEWAY, "ANTHROPIC_DEFAULT_HAIKU_MODEL": "local/chosen"}
        for scenario in ("cap_override", "cap_append", "legacy", "empty_gateway"):
            with self.subTest(scenario=scenario):
                agent = ACPResearchModel(sys.executable, adapter_args(scenario), timeout=5)
                agent.provider_env = {} if scenario == "empty_gateway" else env
                raw = asyncio.run(agent.complete_json("instructions", {"evidence": []}))
                self.assertEqual(json.loads(raw), result()["structured_output"])
        public = run_session(sys.executable, adapter_args("cap_public"), "question", "instructions",
                             "{}", None, with_tools=False, timeout=5, provider_env=env)
        self.assertEqual(public["structured_output"], result()["structured_output"])
        with self.assertRaisesRegex(ClaudeError, "^claude_unavailable$"):
            self.invoke("bad_version")

    def test_single_reported_model_overrides_alias_but_auxiliary_usage_is_not_double_counted(self):
        for scenario, expected in [("quota", "local/reported"), ("quota_multiple", "local/fixture"),
                                   ("quota_invalid", "local/fixture")]:
            with self.subTest(scenario=scenario):
                receipt = _reported_usage(self.invoke(scenario))
                self.assertEqual(receipt["model"], expected)
                self.assertEqual(receipt["inputs"], 40)

    def test_receipt_contains_reported_model_cost_and_usage_only(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "redacted"}):
            reply = self.invoke("ok")
        self.assertNotIn("NEVER_SAVE", json.dumps(reply))
        self.assertEqual(reply["structured_output"], result()["structured_output"])
        self.assertEqual(_reported_usage(reply), {
            "model": "local/fixture", "inputs": 40, "outputs": 11, "read": 7, "write": None,
        })
        self.assertIsNone(reply["num_turns"])
        self.assertEqual(reply["total_cost_usd"], .004)
        self.assertIsNone(_reported_usage(self.invoke("unknown"))["model"])

    def test_public_archive_reopens_real_stdio_receipt_without_cli_or_second_call(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        config = replace(CONFIG, executable=None, acp_executable=sys.executable, acp_args=adapter_args("ok"),
                         profile="local_gateway", model="configured-fixture", provider_env=GATEWAY)
        with patch("backend.research_claude.gateway_reachable", return_value=True):
            reading = analyze(store, config, PACKET, NOW)
            cached = analyze(store, config, PACKET, NOW)
        self.assertTrue(cached.cached)
        self.assertEqual(cached.model, "local/fixture")
        self.assertEqual(reading.id, cached.id)
        self.assertEqual(reading.inputTokens, 40)
        with store.connect() as db:
            cost, data = db.execute("SELECT actual_micros,result FROM claude_research_call").fetchone()
        self.assertEqual(cost, 4000)
        self.assertNotIn("NEVER_SAVE", data)

    def test_task_provider_uses_only_configured_gateway_values(self):
        with patch("backend.research_agent_acp._gateway_env", return_value=GATEWAY):
            model = ACPResearchModel.from_settings({
                "RICHMAN_CLAUDE_ENABLED": "1", "RICHMAN_CLAUDE_PROFILE": "local_gateway",
                "RICHMAN_CLAUDE_ACP_COMMAND": sys.executable, "RICHMAN_CLAUDE_MODEL": "configured-fixture",
            })
        model.args = adapter_args("ok")
        receipt = AgentModelCall(attempt=1, round=1, phase="analysis", startedAt=NOW, durationMs=0, outcome="final")
        raw = asyncio.run(model.complete_json("task", {"evidence": []}, receipt=receipt))
        self.assertEqual(json.loads(raw), result()["structured_output"])
        self.assertEqual((receipt.reportedModel, receipt.inputTokens, receipt.outputTokens, receipt.cacheReadTokens,
                          receipt.estimatedUsd), ("local/fixture", 40, 11, 7, .004))
        self.assertNotIn("NEVER_SAVE", raw)

    def test_rejects_explanations_rpc_errors_and_unfinished_json(self):
        self.assertEqual(_decode_json('```json\n{"a":1}\n```'), {"a": 1})
        for text in ('ok {"a":1}', '{"a":1} after', '```json\n{"a":1}', '[]'):
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_response"):
                _decode_json(text)
        with self.assertRaisesRegex(ClaudeError, "^claude_unavailable$"):
            self.invoke("rpc")

    def test_stop_reason_and_initialization_timeout_are_terminal(self):
        for scenario in ("max_tokens", "cancelled", "refusal"):
            with self.subTest(scenario=scenario):
                with self.assertRaisesRegex(ClaudeError, "claude_invalid_response") as error:
                    self.invoke(scenario)
                self.assertEqual(error.exception.cost, 4000)
        with self.assertRaisesRegex(ClaudeError, "claude_timeout"):
            self.invoke("timeout", timeout=.1)
