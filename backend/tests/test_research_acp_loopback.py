"""Optional real ACP executable → local mock Messages API → full evidence audit.

Set RICHMAN_TEST_ACP_LOOPBACK_COMMAND to the absolute path of a trusted, installed
Claude ACP executable. No package installation, user profile or real key is needed.
"""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.credentials import CredentialStore
from backend.research_agent_acp import run_session
from backend.research_agent_cli import mcp_tool_names
from backend.research_store import ResearchStore
from backend.tests.test_claude_acceptance import MODEL as FIXTURE_MODEL, messages
from scripts.acceptance_acp import configure_acp_settings
from scripts.preview_research import Demonstration


COMMAND = os.environ.get("RICHMAN_TEST_ACP_LOOPBACK_COMMAND")
MODEL = "local/acceptance"
TOKEN = "loopback-test-no-real-key"


def reply(text, stream):
    start = dict(id="msg_test", type="message", role="assistant", model=MODEL, content=[],
                 stop_reason=None, stop_sequence=None, usage=dict(input_tokens=100, output_tokens=1))
    if not stream:
        start.update(content=[{"type": "text", "text": text}], stop_reason="end_turn",
                     usage=dict(input_tokens=100, output_tokens=70))
        return json.dumps(start).encode()
    events = [
        dict(type="message_start", message=start),
        dict(type="content_block_start", index=0, content_block=dict(type="text", text="")),
        dict(type="content_block_delta", index=0, delta=dict(type="text_delta", text=text)),
        dict(type="content_block_stop", index=0),
        dict(type="message_delta", delta=dict(stop_reason="end_turn", stop_sequence=None),
             usage=dict(output_tokens=70)),
        dict(type="message_stop"),
    ]
    return "".join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()


def extract_turn(payload):
    # Some releases also ask for a title, with a different system prompt
    # and a shortened copy of the user message. It is not a research turn.
    if "主机负责执行 tools 中的工具" not in json.dumps(payload.get("system"), ensure_ascii=False):
        return None
    for message in reversed(payload["messages"]):
        content = message["content"]
        for block in ([{"text": content}] if isinstance(content, str) else content):
            _, marker, data = block.get("text", "").partition("当前回合输入如下：")
            if marker:
                return json.JSONDecoder().raw_decode(data.lstrip())[0]
    raise ValueError("missing_task_input")


class Loopback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        if self.path.partition("?")[0] != "/v1/messages" or not 0 < size < 1024 * 1024:
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(size))
        authorized = self.headers.get("Authorization") == "Bearer " + TOKEN
        tools = {tool.get("name") for tool in payload.get("tools", [])}
        checks = {"auth": authorized, "model": payload.get("model") == MODEL,
                  "tools": tools <= self.server.allowed}
        if not all(checks.values()):
            self.server.errors.append([key for key, ok in checks.items() if not ok])
            self.send_error(400)
            return
        if "richman-public-fixture" in json.dumps(payload.get("system")):
            self.server.tools.append(tools)
            if len(self.server.tools) == 1:
                data = messages(True, {"topic": "curve"}).replace(b"StructuredOutput", b"mcp__richman__evidence")
                self.send_body(data.replace(FIXTURE_MODEL.encode(), MODEL.encode()), True)
            else:
                verified = "sample_verification" in json.dumps(payload["messages"])
                self.send_body(reply(json.dumps({"verified": verified}), True), True)
            return
        try:
            turn = extract_turn(payload)
            if turn is not None:
                self.server.stages.append(turn["stage"])
                answer = asyncio.run(Demonstration().complete_json("", turn))
            else:
                answer = "合成样本研究"
        except (ValueError, KeyError, TypeError):
            self.server.errors.append("invalid_research_input")
            self.send_error(400)
            return
        stream = payload.get("stream")
        self.send_body(reply(answer, stream), stream)

    def send_body(self, body, stream):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@skipUnless(COMMAND, "opt in with an installed Claude ACP executable")
class ACPLoopbackTest(TestCase):
    def setUp(self):
        self.assertTrue(Path(COMMAND).is_absolute() and os.access(COMMAND, os.X_OK))
        server = self.server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Loopback))
        server.stages, server.errors, server.tools, server.allowed = [], [], [], set()
        self.env = {
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "ANTHROPIC_AUTH_TOKEN": TOKEN, "ANTHROPIC_DEFAULT_HAIKU_MODEL": MODEL,
        }
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

    def test_adapter_forwards_the_configured_model_and_no_builtin_tools(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / ".claude").mkdir()
        (root / ".claude/settings.json").write_text(json.dumps({"env": self.env}))
        self.enterContext(patch.dict(os.environ, {
            "RICHMAN_DATA_MODE": "demo", "HOME": str(root), "PATH": os.environ["PATH"],
        }, clear=True))
        store = ResearchStore(root / "temporary.sqlite3")
        self.addCleanup(store.close)
        credentials = CredentialStore(store.path)
        settings = configure_acp_settings(credentials, COMMAND, "")
        app = create_app(credentials=credentials, integrations=settings, research_store=store)
        url = "/api/v1/research/agent"
        headers = {"X-Richman-Action": "research", "Origin": "http://127.0.0.1:5173"}
        with TestClient(app, client=("127.0.0.1", 123), base_url="http://127.0.0.1:8000") as client:
            state = client.get(url + "/tasks").raise_for_status().json()["automation"]
            self.assertEqual((state["provider"], state["model"]), ("acp", MODEL))
            body = {key: state[key] for key in ("provider", "model", "policy")}
            self.assertEqual(client.post(url + "/probe", headers=headers, json=body).status_code, 409)
            self.assertFalse(self.server.stages)
            consent = client.put(url + "/automation", headers=headers, json=state["policy"] | {"allowAcp": True})
            body["policy"] = consent.raise_for_status().json()["policy"]
            result = client.post(url + "/probe", headers=headers, json=body).raise_for_status().json()
            self.assertFalse(store.agent_tasks())
        self.assertFalse(self.server.errors)
        self.assertEqual(self.server.stages, ["investigate", "analyze", "challenge"])
        self.assertTrue(result["verified"], result["detail"])
        self.assertEqual(result["toolCalls"], 2)
        self.assertEqual([row["phase"] for row in result["calls"]], ["analysis", "analysis", "challenge"])
        for row in result["calls"]:
            self.assertEqual((row["inputTokens"], row["outputTokens"]), (100, 70))
            self.assertEqual(row["reportedModel"], MODEL)
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_public_session_uses_only_registered_read_only_mcp_tools(self):
        seen = []

        def exchange(action, key):
            seen.append((action, key))
            return {"sample_verification": 1}

        self.server.allowed = set(mcp_tool_names(False))
        result = run_session(COMMAND, (), "Public sample", "richman-public-fixture", "{}", exchange,
                             provider_env=self.env, timeout=45)
        self.assertFalse(self.server.errors)
        self.assertEqual(self.server.tools, [self.server.allowed, self.server.allowed])
        self.assertEqual(seen, [("evidence", "curve")])
        self.assertEqual(result["structured_output"], {"verified": True})
        self.assertNotIn(TOKEN, json.dumps(result))
