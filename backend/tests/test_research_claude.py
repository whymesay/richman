from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_claude import ClaudeConfig, ClaudeError, Packet, _invoke, analyze, budget
from backend.research_public import PublicBatch, PublicFact
from backend.research_store import ResearchStore


NOW = datetime(2026, 12, 18, 14, tzinfo=UTC)
ROOT = "/api/v1/research/claude"
HEADERS = {"X-Richman-Action": "research", "Origin": "http://127.0.0.1:5173"}
CONFIG = ClaudeConfig("/test/claude", True, 100000, 200000, "local_gateway", "gateway/test",
                      {"ANTHROPIC_AUTH_TOKEN": "secret-token"})
FACT = PublicFact(label="美债期限利差", date=date(2026, 12, 16), value=10, unit="bp", source="treasury",
                  url="https://home.treasury.gov/source", basis="10 年减 2 年")
PACKET = Packet(focus="curve", subject="美国国债", facts=[FACT], demo=False)


def result(**updates):
    return {
        "type": "result", "is_error": False, "subtype": "success", "total_cost_usd": 0.02416,
        "modelUsage": {"vendor/actual-model": {}}, "usage": {"input_tokens": 1024, "output_tokens": 123},
        "structured_output": {
            "observation": {"text": "期限利差为正。", "refs": ["E1"]},
            "counterpoint": {"text": "单一时点无从推断趋势。", "refs": ["E1"]},
            "nextCheck": {"text": "跟踪后续利差变化。", "refs": ["E1"]},
        }, **updates,
    }


def output(payload):
    return CompletedProcess([], 0, json.dumps(payload).encode(), b"private-stderr")


class ClaudeTest(TestCase):
    def test_compact_public_prompt_reconstructs_every_reference_and_unit(self):
        for focus, subject in (("reserves", "美联储资产负债与银行准备金"), ("quality", "XNAS:MSFT"), ("cash", "XNAS:MSFT"), ("positions", "金融期货持仓"),
                               ("flows", "美国跨境证券资金"), ("policy", "美联储议息窗口")):
            facts = [FACT.model_copy(update={
                "date": date(year, 12, 16), "start": date(year, 9, 1) if i % 2 else None,
                "filed": date(year, 12, 17) if i < 6 else None,
                "label": f"指标{i}", "value": i - 7, "unit": "bp" if i % 3 else "%",
                "basis": "口径甲" if i < 6 else "口径乙",
            }) for year in (2025, 2026) for i in range(12)]
            packet = Packet(focus=focus, subject=subject, facts=facts, demo=False)
            prompt = packet.prompt()
            payload = json.loads(prompt)
            self.assertNotIn("https", prompt)
            if "facts" in payload:
                rows = payload["facts"]
            else:
                rows = []
                for group in payload["groups"]:
                    columns = group.pop("columns")
                    for row in group.pop("rows"):
                        local = {key: val for key, val in zip(columns, row, strict=True) if val is not None}
                        rows.append({**group, **local})
            expected = [{"ref": f"E{i}", **f.model_dump(mode="json", exclude={"url"}, exclude_none=True)}
                        for i, f in enumerate(facts, 1)]
            self.assertEqual(rows, expected)
            if focus in ("positions", "flows"):
                self.assertIn("groups", payload)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.sqlite3"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)

    def limits(self, clock=NOW):
        with self.store.connect() as db:
            return budget(db, CONFIG, clock)

    def test_gateway_accepts_only_loopback_and_allowed_settings(self):
        with patch.dict("os.environ", {"RICHMAN_CLAUDE_CALL_USD": "NaN"}, clear=True):
            for host, allowed in (("127.0.0.1:1337", True), ("[::1]:1234", True), ("localhost:8080", False),
                                  ("127.0.0.1:123@other.org", False), ("example.com:8888", False),
                                  ("127.0.0.1:80?other", False), ("127.0.0.1:80/v1", True),
                                  ("127.0.0.1:80/v1\n", False), ("127.0.0.1:80/\\app", False)):
                env = {"ANTHROPIC_BASE_URL": "http://" + host, "ANTHROPIC_AUTH_TOKEN": "test-secret",
                       "ANTHROPIC_DEFAULT_HAIKU_MODEL": "gateway/test", "PRIVATE": "must-not-forward"}
                with patch.object(Path, "read_text", return_value=json.dumps({"env": env})):
                    config = ClaudeConfig.from_settings({
                        "RICHMAN_CLAUDE_ENABLED": "1", "RICHMAN_CLAUDE_PROFILE": "local_gateway",
                    })
                self.assertEqual(config.configured, allowed, host)
                self.assertEqual(config.per_call, 0)
                self.assertNotIn("PRIVATE", config.provider_env)
                self.assertNotIn("test-secret", repr(config))

    def test_settings_mapping_ignores_feature_environment_overrides(self):
        with patch.dict("os.environ", {
            "RICHMAN_CLAUDE_ENABLED": "1", "RICHMAN_CLAUDE_PROFILE": "local_gateway",
            "RICHMAN_CLAUDE_MODEL": "env-model", "RICHMAN_CLAUDE_ACP_COMMAND": "env-acp",
            "RICHMAN_CLAUDE_ACP_ARGS": "--from-env",
        }, clear=True), patch.object(Path, "read_text", return_value=json.dumps({"env": {
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:1337", "ANTHROPIC_AUTH_TOKEN": "token",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": "gateway/default",
        }})), patch("backend.research_claude.shutil.which", return_value=None):
            config = ClaudeConfig.from_settings({})
        self.assertFalse(config.enabled)
        self.assertEqual(config.profile, "direct")
        self.assertEqual(config.model, "haiku")
        self.assertIsNone(config.acp_executable)
        self.assertEqual(config.acp_args, ())

    def test_cli_uses_isolated_stdin_and_only_terminal_result(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "secret", "RICHMAN_SEC_USER_AGENT": "email",
                                       "ANTHROPIC_API_KEY": "secret"}), patch(
                "backend.research_claude.subprocess.run", return_value=output([{"type": "system"}, result()])) as call:
            reading = analyze(self.store, CONFIG, PACKET, NOW)
        self.assertFalse(reading.cached)
        self.assertEqual(reading.model, "vendor/actual-model")
        command, = call.call_args.args
        options = call.call_args.kwargs
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertTrue({"--strict-mcp-config", "--safe-mode", "--restricted", "--no-session-persistence"} <= set(command))
        self.assertEqual(command[command.index("--max-budget-usd") + 1], "0.1")
        self.assertEqual(command[command.index("--max-turns") + 1], "1")
        self.assertNotIn("CLAUDE_CODE_MAX_OUTPUT_TOKENS", options["env"])
        self.assertEqual(options["env"]["CLAUDE_CODE_MAX_RETRIES"], "0")
        self.assertEqual(options["env"]["MAX_STRUCTURED_OUTPUT_RETRIES"], "1")
        self.assertEqual(options["input"], PACKET.prompt().encode())
        self.assertNotIn("https", PACKET.prompt())
        self.assertNotIn("secret-token", str(command))
        self.assertEqual(options["cwd"], options["env"]["HOME"])
        self.assertEqual(options["cwd"], options["env"]["TMPDIR"])
        self.assertNotIn("USER", options["env"])
        self.assertFalse(Path(options["cwd"]).exists())
        self.assertFalse({"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "RICHMAN_SEC_USER_AGENT"} & set(options["env"]))
        with patch("backend.research_claude._invoke", side_effect=AssertionError):
            reopened = analyze(ResearchStore(self.path), CONFIG, PACKET, NOW + timedelta(days=2))
        self.assertTrue(reopened.cached)
        self.assertEqual(reopened.id, reading.id)
        self.assertEqual(self.limits().callsToday, 1)
        self.assertEqual(self.limits().estimatedTodayUsd, 0.02416)
        self.assertEqual(self.limits().reservedUsd, 0.1)

    def test_rejects_cli_errors_without_disclosing_raw_output(self):
        for payload, error in (([result(), result()], "invalid_response"), ([], "invalid_response"),
                               (result(is_error=True, result="Not logged in: private"), "login_required"),
                               (result(subtype="error_max_budget_usd"), "call_limit")):
            with patch("backend.research_claude.subprocess.run", return_value=output(payload)):
                with self.assertRaisesRegex(ClaudeError, "^claude_" + error + "$"):
                    _invoke(CONFIG, "test")
        with patch("backend.research_claude.subprocess.run", side_effect=TimeoutExpired(["secret"], 3)):
            with self.assertRaisesRegex(ClaudeError, "^claude_timeout$"):
                _invoke(CONFIG, "test")

    def test_validation_errors_keep_overage_and_prevent_retry(self):
        invalid = result(total_cost_usd=0.10000001)
        invalid["structured_output"]["counterpoint"]["refs"] = ["E2"]
        with patch("backend.research_claude._invoke", return_value=invalid) as call:
            with self.assertRaisesRegex(ClaudeError, "invalid_citations"):
                analyze(self.store, CONFIG, PACKET, NOW)
            with self.assertRaisesRegex(ClaudeError, "daily_limit"):
                analyze(ResearchStore(self.path), CONFIG, PACKET, NOW)
            call.assert_called_once()
        limits = self.limits()
        self.assertEqual((limits.reservedUsd, limits.failedToday, limits.unpricedToday), (0.100001, 1, 0))
        self.assertEqual(self.limits(NOW + timedelta(days=1)).reservedUsd, 0)

    def test_unknown_model_extra_fields_unsupported_numbers_and_duplicates(self):
        invalid_number = result()
        invalid_number["structured_output"]["observation"]["text"] = "增长 42%"
        duplicate = result()
        duplicate["structured_output"]["nextCheck"]["refs"] = ["E1", "E1"]
        for item in [invalid_number, duplicate, result(modelUsage={}), result(usage={"input_tokens": -2}),
                     result(structured_output={**result()["structured_output"], "other": "unverified"})]:
            with patch("backend.research_claude._invoke", return_value=item), self.assertRaises(ClaudeError):
                analyze(self.store, replace(CONFIG, daily=1000000), PACKET, NOW)
        self.assertEqual(self.limits().failedToday, 5)

    def test_inflight_lock_and_lost_client_reservation(self):
        def invoke(config, prompt):
            self.assertEqual(self.limits().pendingToday, 1)
            with self.assertRaisesRegex(ClaudeError, "busy"):
                analyze(ResearchStore(self.path), config, PACKET, NOW)
            raise ClaudeError("claude_timeout")

        with patch("backend.research_claude._invoke", side_effect=invoke), self.assertRaisesRegex(ClaudeError, "timeout"):
            analyze(self.store, CONFIG, PACKET, NOW)
        self.assertEqual(self.limits().unpricedToday, 1)
        with patch("backend.research_claude._invoke", return_value=result()):
            analyze(self.store, CONFIG, PACKET, NOW)
        self.assertEqual(self.limits().callsToday, 2)

    def test_monthly_budget_survives_daily_reset_keeps_failed_costs_and_allows_cached_results(self):
        config = replace(CONFIG, monthly=200000)
        first = datetime(2026, 12, 30, 23, tzinfo=UTC)
        second = first + timedelta(hours=1)
        later = datetime(2027, 1, 1, tzinfo=UTC)
        packet = PACKET.model_copy(update={"facts": [FACT.model_copy(update={"value": 11})]})
        with patch("backend.research_claude._invoke", return_value=result()) as invoke:
            saved = analyze(self.store, config, PACKET, first)
            invoke.side_effect = ClaudeError("claude_timeout")
            with self.assertRaisesRegex(ClaudeError, "timeout"):
                analyze(self.store, config, packet, second)
            with self.assertRaisesRegex(ClaudeError, "monthly_limit"):
                analyze(self.store, config, packet, second)
            self.assertEqual(analyze(self.store, config, PACKET, second).id, saved.id)
            self.assertEqual(invoke.call_count, 2)
            invoke.side_effect = None
            self.assertFalse(analyze(self.store, config, packet, later).cached)
        with self.store.connect() as db:
            db.execute("INSERT INTO public_request_usage VALUES('2026-12-29','fred',1,1200)")
            db.execute("INSERT INTO public_request_usage VALUES('2026-12-29','treasury',2,2000)")
            db.execute("INSERT INTO public_request_usage VALUES('2026-12-30','fred',1,1300)")
            data = budget(db, config, second)
            self.assertEqual(data.callsToday, 1)
            self.assertEqual(data.month.month, "2026-12")
            self.assertEqual(data.month.limitUsd, .2)
            self.assertEqual(data.month.reservedUsd, .2)
            self.assertEqual(data.month.estimatedUsd, .02416)
            self.assertEqual([(d.day.day, d.calls, d.successes, d.unpriced, d.requests, d.bytesRead)
                              for d in data.month.days], [(31, 1, 0, 1, 0, 0), (30, 1, 1, 0, 1, 1300), (29, 0, 0, 0, 3, 3200)])
            january = budget(db, config, later)
            self.assertEqual(len(january.month.days), 1)
            self.assertEqual(january.month.reservedUsd, .1)

    def test_monthly_limit_is_optional_and_invalid_limits_block_new_calls(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(ClaudeConfig.from_settings({}).monthly)
        for limit in ("0", "", "NaN", "311"):
            with patch.dict("os.environ", {"RICHMAN_CLAUDE_MONTH_USD": limit}, clear=True):
                config = replace(CONFIG, monthly=ClaudeConfig.from_settings({}).monthly)
                with self.assertRaisesRegex(ClaudeError, "monthly_limit"):
                    analyze(self.store, config, PACKET, NOW)
        self.assertFalse(self.limits().callsToday)

    def test_no_live_call_for_demo_disabled_or_oversized(self):
        for packet, config in ((PACKET, replace(CONFIG, enabled=False)), (PACKET, replace(CONFIG, per_call=0)),
                               (PACKET.model_copy(update={"demo": True}), CONFIG),
                               (PACKET.model_copy(update={"facts": [FACT] * 100}), CONFIG)):
            with patch("backend.research_claude._invoke", side_effect=AssertionError), self.assertRaises(ClaudeError):
                analyze(self.store, config, packet, NOW)
        self.assertEqual(self.limits().callsToday, 0)

    def test_rejects_unresolved_model_aliases_and_unstructured_usage(self):
        for usage in ({"haiku": {}}, {"unknown": {}}, {"routing/model": "unknown"}):
            with patch("backend.research_claude._invoke", return_value=result(modelUsage=usage)), \
                    self.assertRaisesRegex(ClaudeError, "invalid_response"):
                analyze(self.store, replace(CONFIG, daily=500000), PACKET, NOW)
        self.assertEqual(self.limits().failedToday, 3)
        self.assertEqual(self.limits().successesToday, 0)

    def test_incomplete_or_misaligned_evidence_does_not_reserve_budget(self):
        cpi = FACT.model_copy(update={"source": "fred:CPIAUCSL", "start": date(2026, 10, 1), "label": "美国 CPI 环比变化",
                                      "basis": "季调 · 观测月，非首发口径", "unit": "%"})
        jobs = cpi.model_copy(update={"source": "fred:UNRATE", "start": date(2026, 11, 1),
                                      "label": "美国失业率环比变化", "unit": "个百分点"})
        for facts in ([cpi], [cpi, jobs], [cpi, jobs.model_copy(update={"start": cpi.start, "date": NOW.date()})]):
            packet = Packet(subject="美国宏观", focus="inflation", facts=facts, demo=False)
            with patch("backend.research_claude._invoke", side_effect=AssertionError), \
                    self.assertRaisesRegex(ClaudeError, "ineligible"):
                analyze(self.store, CONFIG, packet, NOW)
        self.assertEqual(self.limits().callsToday, 0)


class ClaudeApiTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live",
        }, clear=True))
        self.store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "archive.sqlite3")
        app = create_app(provider=DemoUsEquityProvider(), research_store=self.store)
        self.now = NOW
        app.state.research.now = lambda: self.now
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)))
        self.enterContext(patch.object(ClaudeConfig, "from_settings", return_value=CONFIG))
        self.fetch = self.enterContext(patch("backend.research_public.fetch_public",
                                             return_value=PublicBatch(facts=[FACT], fingerprint="v1")))
        self.invoke = self.enterContext(patch("backend.research_claude._invoke", return_value=result()))

    def preview(self, **params):
        response = self.client.get(ROOT + "/preview", params=params).raise_for_status()
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def post(self, action, **params):
        return self.client.post(f"{ROOT}/{action}", headers=HEADERS, json=params)

    def test_topic_refresh_rejects_stale_preview_even_after_cooldown(self):
        token = self.preview()["refreshId"]
        self.assertRegex(token, r"^[a-f0-9]{64}$")
        self.assertIsNone(self.preview(focus="workingCapital")["refreshId"])
        self.assertEqual(self.post("refresh", refreshId="invalid").status_code, 422)
        self.assertEqual(self.post("refresh", focus="inflation", refreshId=token).status_code, 409)
        self.now += timedelta(days=1)
        self.assertEqual(self.post("refresh", refreshId=token).status_code, 409)
        self.now = NOW
        self.fetch.assert_not_called()
        self.assertIsNone(self.post("refresh", refreshId=token).raise_for_status().json()["refreshId"])
        self.now += timedelta(hours=7)
        self.assertTrue(self.preview()["refreshable"])
        self.assertEqual(self.post("refresh", refreshId=token).json()["detail"], "claude_source_changed")
        with patch("backend.research_claude_api.refresh_feed", return_value=None):
            self.assertEqual(self.post("refresh", refreshId=self.preview()["refreshId"]).status_code, 409)
        self.fetch.assert_called_once()
        self.invoke.assert_not_called()

    def test_topic_confirmation_cannot_add_or_remove_fallback(self):
        selection = dict(focus="quality", instrument="XNAS:MSFT")
        both = self.preview(**selection)["refreshId"]
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}):
            latest = self.preview(**selection)["refreshId"]
            self.assertTrue(latest)
            self.assertNotEqual(latest, both)
            self.assertEqual(self.post("refresh", refreshId=both, **selection).status_code, 409)
        self.assertEqual(self.post("refresh", refreshId=latest, **selection).status_code, 409)
        self.fetch.assert_not_called()

    def test_board_download_is_bound_to_day_provider_and_snapshot(self):
        def sources():
            plan = self.client.get(ROOT + "/board").raise_for_status().json()["plan"]
            return {row["provider"]: row["refreshId"] for row in plan["sources"]}

        versions = sources()
        token = versions["treasury"]
        self.assertRegex(token, r"^[a-f0-9]{64}$")
        self.assertNotEqual(versions["tips"], token)
        payload = {"provider": "treasury", "refreshId": token}
        action = "board/refresh"
        self.assertEqual(self.client.post(ROOT + "/" + action, json=payload).status_code, 403)
        self.assertEqual(self.post(action, **payload, url="https://example.com").status_code, 422)
        for key in ("local", "sec"):
            self.assertEqual(self.post(action, provider=key, refreshId=token).status_code, 403)
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            self.assertEqual(self.post(action, **payload).status_code, 403)
        self.assertEqual(self.post(action, provider="tips", refreshId=token).status_code, 409)
        self.now += timedelta(days=1)
        self.assertEqual(self.post(action, **payload).json()["detail"], "board_source_changed")
        self.now = NOW
        self.fetch.assert_not_called()
        receipt = self.post(action, **payload).raise_for_status().json()
        self.assertEqual(receipt, {"outcome": "verified", "requests": 0, "bodyBytes": 0})
        self.assertIsNone(sources()["treasury"])
        self.now += timedelta(hours=7)
        self.assertNotEqual(sources()["treasury"], token)
        self.assertEqual(self.post(action, **payload).status_code, 409)
        self.fetch.assert_called_once()
        self.invoke.assert_not_called()

    def test_board_requires_the_full_fallback_budget_even_if_the_minimum_would_fit(self):
        row = next(row for row in self.client.get(ROOT + "/board").json()["plan"]["sources"]
                   if row["provider"] == "microsoft_ir")
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}):
            self.assertEqual(self.post("board/refresh", provider="microsoft_ir", refreshId=row["refreshId"]).status_code, 409)
        self.fetch.assert_not_called()
        self.invoke.assert_not_called()

    def test_board_plan_deduplicates_actual_dependencies_and_honours_both_limits(self):
        with patch.object(ClaudeConfig, "from_settings", return_value=replace(CONFIG, monthly=199999)), patch.dict(
                "os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_MONTH": "1"}):
            reply = self.client.get(ROOT + "/board").raise_for_status()
        data = reply.json()
        topics = {item["id"] for item in data["topics"]}
        self.assertEqual(len(topics), 26)
        plan = data["plan"]
        self.assertEqual((plan["remainingRequests"], plan["remainingCalls"], plan["callLimitUsd"]), (1, 1, .10))
        sources = {row["provider"]: row for row in plan["sources"]}
        self.assertEqual(len(sources), len(plan["sources"]))
        self.assertEqual(len(sources), 12)
        self.assertEqual(set(sources["micron_ir"]["topicIds"]), {"MU", "MU.balance", "MU.cash", "profitBridge", "perShare", "workingCapital"})
        self.assertEqual(sources["micron_ir"]["availability"], "quota")
        self.assertEqual(set(sources["treasury"]["topicIds"]), {"curve", "macroBrief", "realRates", "policy", "policyPath", "positionRates"})
        self.assertEqual(set(sources["cftc"]["topicIds"]), {"positions", "positionRates"})
        self.assertEqual(set().union(*(row["topicIds"] for row in plan["sources"])), topics)
        self.assertNotIn("secret-token", reply.text)
        with patch.object(ClaudeConfig, "from_settings", return_value=replace(CONFIG, enabled=False)):
            plan = self.client.get(ROOT + "/board").raise_for_status().json()["plan"]
            self.assertIsNone(plan["remainingCalls"])
            self.assertIsNone(plan["callLimitUsd"])
        self.invoke.assert_not_called()
        self.fetch.assert_not_called()

    def test_board_distinguishes_evidence_reuse_config_change_and_new_observation(self):
        def board():
            reply = self.client.get(ROOT + "/board").raise_for_status()
            self.assertEqual(reply.headers["cache-control"], "no-store")
            self.assertNotIn("secret-token", reply.text)
            self.assertNotIn("structured_output", reply.text)
            self.assertNotIn('"prompt"', reply.text)
            self.assertTrue(reply.json()["consistent"])
            rows = reply.json()["topics"]
            self.assertEqual(len(rows), 26)
            return next(r for r in rows if r["packet"]["focus"] == "curve")

        self.assertEqual(board()["state"], "missing")
        self.assertIsNone(board()["evidenceVersion"])
        self.fetch.assert_not_called()
        view = self.post("refresh").raise_for_status().json()
        self.assertEqual(board()["state"], "available")
        version = board()["evidenceVersion"]
        self.assertRegex(version, r"^[a-f0-9]{64}$")
        self.invoke.assert_not_called()
        item = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        card = board()
        self.assertEqual(card["state"], "reusable")
        self.assertEqual(card["evidenceVersion"], version)
        self.assertEqual(card["reference"]["id"], item["id"])
        self.assertEqual(card["packet"], view["packet"])
        self.assertEqual(card["promptBytes"], view["promptBytes"])
        with patch.object(ClaudeConfig, "from_settings", return_value=replace(CONFIG, model="changed")):
            self.assertEqual(board()["state"], "same_data")
            self.assertEqual(board()["evidenceVersion"], version)
        self.now += timedelta(hours=7)
        self.fetch.return_value = PublicBatch(facts=[FACT.model_copy(update={"value": 55})], fingerprint="v2")
        self.post("refresh").raise_for_status()
        changed = board()
        self.assertEqual(changed["state"], "changed")
        self.assertNotEqual(changed["evidenceVersion"], version)
        self.assertEqual(changed["reference"]["model"], item["model"])
        self.assertEqual(changed["packet"]["facts"][0]["value"], 55)
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            demo = self.client.get(ROOT + "/board").raise_for_status().json()
            self.assertTrue(demo["demo"])
            self.assertFalse(demo["topics"])
        self.invoke.assert_called_once()
        self.assertEqual(self.fetch.call_count, 2)

    def test_monthly_data_budget_hides_refresh_but_keeps_cached_evidence(self):
        initial = self.post("refresh").raise_for_status().json()
        self.now += timedelta(days=1)
        with self.store.connect() as db:
            db.execute("INSERT INTO public_request_usage VALUES (?, 'fred', 2, 42)", (NOW.date().isoformat(),))
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_MONTH": "2"}):
            view = self.post("refresh").raise_for_status().json()
            self.assertFalse(view["refreshable"])
            self.assertEqual(view["packet"], initial["packet"])
            self.assertEqual(view["publicUsage"]["remaining"], 0)
            self.assertEqual(view["publicUsage"]["requestsToday"], 0)
            self.assertEqual(view["publicUsage"]["requestsThisMonth"], 2)
            self.assertIn("本月公开数据请求", str(view["notices"]))
            cards = self.client.get(ROOT + "/sources").raise_for_status().json()
            self.assertTrue(all(row["availability"] != "ready" for row in cards))
        self.fetch.assert_called_once()
        self.invoke.assert_not_called()

    def test_invalid_usage_disables_only_the_affected_action_without_losing_history(self):
        view = self.post("refresh").raise_for_status().json()
        self.now += timedelta(days=1)
        with self.store.connect() as db:
            db.execute("INSERT INTO public_request_usage VALUES (?, 'fred', -1, 2)", (NOW.date().isoformat(),))
        data = self.post("refresh").raise_for_status().json()
        self.assertFalse(data["publicUsage"]["ledgerValid"])
        self.assertEqual(data["publicUsage"]["remaining"], 0)
        self.assertFalse(data["refreshable"])
        self.assertEqual(data["packet"], view["packet"])
        self.assertEqual(self.client.get(ROOT + "/usage?month=2026-12").status_code, 409)
        self.fetch.assert_called_once()
        report = self.post("analyze", packetId=data["packetId"]).raise_for_status().json()
        with self.store.connect() as db:
            db.execute("UPDATE public_request_usage SET attempts=1")
            db.execute("UPDATE claude_research_call SET actual_micros=-1")
        reading = self.preview()
        self.assertTrue(reading["publicUsage"]["ledgerValid"])
        self.assertTrue(reading["refreshable"])
        self.assertFalse(reading["budget"]["ledgerValid"])
        self.assertEqual(reading["cached"]["id"], report["id"])
        self.assertEqual(self.client.get(ROOT + "/usage?month=2026-12").status_code, 409)
        self.fetch.return_value = PublicBatch(facts=[FACT.model_copy(update={"value": 55})], fingerprint="v2")
        new = self.post("refresh").raise_for_status().json()
        self.assertFalse(new["eligible"])
        self.assertIsNone(new["cached"])
        self.assertEqual(self.post("analyze", packetId=new["packetId"]).status_code, 422)
        self.invoke.assert_called_once()

    def test_board_skips_invalid_packets_and_does_not_require_write_access(self):
        self.post("refresh").raise_for_status()
        with patch.object(self.store, "read_only", True):
            rows = self.client.get(ROOT + "/board").raise_for_status().json()["topics"]
            row = next(r for r in rows if r["packet"]["focus"] == "curve")
            self.assertEqual(row["state"], "available")
            self.assertFalse(self.preview()["eligible"])
        invalid = PublicBatch(facts=[FACT.model_copy(update={"label": "unverified"})], fingerprint="bad")
        with self.store.connect() as db:
            db.execute("UPDATE public_research_feed SET data=?", (invalid.model_dump_json(),))
        reply = self.client.get(ROOT + "/board").raise_for_status()
        self.assertNotIn("unverified", reply.text)
        row = next(r for r in reply.json()["topics"] if r["packet"]["focus"] == "curve")
        self.assertEqual(row["state"], "blocked")
        self.assertIsNone(row["promptBytes"])
        self.invoke.assert_not_called()

    def test_source_catalog_is_local_and_deduplicates_topics_and_costs(self):
        self.post("refresh").raise_for_status()
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}):
            reply = self.client.get(ROOT + "/sources").raise_for_status()
            self.assertEqual(reply.headers["cache-control"], "no-store")
            cards = {card["provider"]: card for card in reply.json()}
            self.assertEqual(len(reply.json()), 12)
            self.assertEqual(cards["etf"]["focus"], "etf")
            self.assertEqual(cards["h41"]["maxRequests"], 1)
            self.assertEqual(cards['tips']['maxRequests'], 1)
            self.assertEqual(cards["treasury"]["availability"], "cooldown")
            self.assertEqual(cards["treasury"]["latestDates"], ["2026-12-16"])
            self.assertEqual(cards["micron_ir"]["availability"], "quota")
            self.assertEqual(cards["micron_ir"]["minRequests"], 2)
            self.assertEqual(cards["apple_ir"]["availability"], "ready")
            self.assertEqual(cards["apple_ir"]["maxRequests"], 2)
            self.assertNotIn("secret-token", reply.text)
            self.assertNotIn("https:", reply.text)
            skipped = self.post("refresh", focus="quality", instrument="XNAS:MU").raise_for_status().json()
            self.assertFalse(skipped["refreshable"])
            self.assertIn("剩余额度不足", str(skipped["notices"]))
            self.assertEqual(skipped["feedState"], "empty")
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            self.assertEqual(self.client.get(ROOT + "/sources").json(), [])
        self.fetch.assert_called_once()
        self.invoke.assert_not_called()

    def test_preview_does_not_transmit_and_refuses_unexpected_input(self):
        self.assertFalse(self.preview()["eligible"])
        self.assertNotIn("secret-token", json.dumps(self.preview()))
        for headers in ({}, {**HEADERS, "Origin": "https://outside.test"},
                        {**HEADERS, "Origin": "http://127.0.0.1:5555"}, {**HEADERS, "Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.client.post(ROOT + "/refresh", json={}, headers=headers).status_code, 403)
        self.assertEqual(self.post("refresh", url="https://ignored").status_code, 422)
        self.assertEqual(self.post("refresh", focus="curve", instrument="XNAS:AAPL").status_code, 422)
        self.assertEqual(self.post("refresh", focus="cash", instrument="XNAS:UNKNOWN").status_code, 422)
        self.assertEqual(self.post("analyze", prompt="my-private-question", packetId="0" * 64).status_code, 422)
        self.assertEqual(self.post("analyze", packetId=self.preview()["packetId"]).status_code, 422)
        self.assertEqual(self.client.get(ROOT + "/history/absent").status_code, 404)
        self.fetch.assert_not_called()
        self.invoke.assert_not_called()

    def test_changed_limits_or_gateway_require_new_consent_but_preserve_cached_reading(self):
        original = self.post("refresh").raise_for_status().json()
        for change in (dict(per_call=150000), dict(daily=500000), dict(monthly=2000000),
                       dict(provider_env={"ANTHROPIC_BASE_URL": "http://127.0.0.1:9231"})):
            with self.subTest(change=change), patch.object(ClaudeConfig, "from_settings", return_value=replace(CONFIG, **change)):
                updated = self.preview()
                self.assertNotEqual(original["packetId"], updated["packetId"])
                self.assertEqual(original["prompt"], updated["prompt"])
                rejected = self.post("analyze", packetId=original["packetId"])
                self.assertEqual((rejected.status_code, rejected.json()["detail"]), (409, "claude_packet_changed"))
        self.invoke.assert_not_called()
        first = self.post("analyze", packetId=original["packetId"]).raise_for_status().json()
        with patch.object(ClaudeConfig, "from_settings", return_value=replace(CONFIG, monthly=0)):
            changed = self.preview()
            self.assertEqual(changed["cached"]["id"], first["id"])
            self.assertTrue(self.post("analyze", packetId=changed["packetId"]).json()["cached"])
            self.invoke.assert_called_once()

    def test_preview_reuse_stale_consent_and_frozen_history(self):
        view = self.post("refresh").raise_for_status().json()
        self.assertTrue(view["eligible"])
        self.assertFalse(view["refreshable"])
        self.post("refresh").raise_for_status()
        self.fetch.assert_called_once()
        self.invoke.assert_not_called()
        first = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        self.assertFalse(first["cached"])
        self.assertTrue(self.post("analyze", packetId=view["packetId"]).json()["cached"])
        self.assertEqual(self.preview()["cached"]["id"], first["id"])
        self.fetch.return_value = PublicBatch(facts=[FACT.model_copy(update={"value": 15})], fingerprint="v2")
        self.now += timedelta(hours=6)
        updated = self.post("refresh").raise_for_status().json()
        self.assertIsNone(updated["cached"])
        rejected = self.post("analyze", packetId=view["packetId"])
        self.assertEqual((rejected.status_code, rejected.json()["detail"]), (409, "claude_packet_changed"))
        self.invoke.assert_called_once_with(CONFIG, view["prompt"])
        archive = self.client.get(ROOT + "/history/" + first["id"]).raise_for_status().json()
        self.assertIsNone(archive.pop("radarEventId"))
        recorded = archive.pop("receipt")
        self.assertEqual(archive, {"packet": view["packet"], "result": first})
        self.assertEqual(recorded["prompt"], view["prompt"])
        self.assertEqual(recorded["origin"], "recorded")
        self.assertEqual(recorded["instructions"], view["instructions"])
        self.assertEqual(self.client.get(ROOT + "/history").json()[0]["model"], first["model"])

    def test_receipt_survives_a_prompt_change_and_excludes_raw_events_and_credentials(self):
        self.invoke.return_value = result(
            usage={"input_tokens": 124, "cache_read_input_tokens": 420, "cache_creation_input_tokens": True},
            duration_ms=5700, session_id="private-session", result="untrusted-message",
        )
        view = self.post("refresh").raise_for_status().json()
        item = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        with patch("backend.research_claude.SYSTEM", "new instructions"):
            reply = self.client.get(ROOT + "/history/" + item["id"]).raise_for_status()
        receipt = reply.json()["receipt"]
        self.assertEqual(receipt["origin"], "recorded")
        self.assertEqual(receipt["profile"], "local_gateway")
        self.assertEqual(receipt["configuredModel"], "gateway/test")
        self.assertEqual(reply.json()["result"]["model"], "vendor/actual-model")
        self.assertEqual(receipt["callLimitUsd"], .1)
        self.assertEqual(receipt["instructions"], view["instructions"])
        self.assertEqual(receipt["promptSha256"], sha256(view["prompt"].encode()).hexdigest())
        self.assertEqual(receipt["cacheReadTokens"], 420)
        self.assertIsNone(receipt["cacheWriteTokens"])
        self.assertEqual(receipt["durationMs"], 5700)
        self.assertIn("observation", json.loads(receipt["responseSchema"])["properties"])
        with self.store.connect() as db:
            raw = db.execute("SELECT result FROM claude_research_call").fetchone()[0]
        for secret in ("secret-token", "private-session", "untrusted-message", "/test/claude"):
            self.assertNotIn(secret, reply.text + raw)
        self.invoke.assert_called_once()

    def test_legacy_requests_require_identical_reuse_key_including_model_and_instructions(self):
        view = self.post("refresh").raise_for_status().json()
        item = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        with self.store.connect() as db:
            db.execute("UPDATE claude_research_call SET result=?", (json.dumps(item),))
        url = ROOT + "/history/" + item["id"]
        receipt = self.client.get(url).raise_for_status().json()["receipt"]
        self.assertEqual(receipt["origin"], "reconstructed")
        self.assertEqual(receipt["prompt"], view["prompt"])
        self.assertIsNone(receipt["durationMs"])
        with patch("backend.research_claude.SYSTEM", "new instructions"):
            self.assertIsNone(self.client.get(url).raise_for_status().json()["receipt"])
        with patch.object(ClaudeConfig, "from_settings", return_value=replace(CONFIG, model="new")):
            self.assertIsNone(self.client.get(url).raise_for_status().json()["receipt"])
        self.invoke.assert_called_once()

    def test_changed_numeric_fact_or_valid_sounding_replacement_is_detected_without_repaying(self):
        view = self.post("refresh").raise_for_status().json()
        item = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        with self.store.connect() as db:
            raw, saved = db.execute("SELECT packet,result FROM claude_research_call").fetchone()
        altered = json.loads(saved)
        altered["reading"]["nextCheck"]["text"] = "更换后的核查内容。"
        changed = json.loads(raw)
        changed["facts"][0]["value"] *= 2
        for packet, result in ((raw, json.dumps(altered)), (json.dumps(changed), saved)):
            with self.store.connect() as db:
                db.execute("UPDATE claude_research_call SET packet=?,result=?", (packet, result))
            self.assertEqual(self.client.get(ROOT + "/history/" + item["id"]).status_code, 409)
            self.assertFalse(self.preview()["eligible"])
            self.assertEqual(self.post("analyze", packetId=view["packetId"]).status_code, 422)
        self.invoke.assert_called_once()

    def test_cost_breakdown_keeps_unknown_overages_and_never_returns_raw_inputs(self):
        view = self.post("refresh").raise_for_status().json()
        self.invoke.return_value = result(modelUsage={"provider/model": {}, "vendor/another": {}})
        self.post("analyze", packetId=view["packetId"]).raise_for_status()
        self.post("analyze", packetId=view["packetId"]).raise_for_status()
        with self.store.connect() as db:
            for ident, started, cost in [("failed", NOW, 145000), ("missing", NOW, None),
                                         ("old", NOW.replace(month=11), 2000), ("future", NOW + timedelta(days=1), 1500)]:
                db.execute("""
                    INSERT INTO claude_research_call (id,started,state,reserved_micros,actual_micros,cache_key)
                    VALUES (?,?,'claude_timeout',100000,?,'private-key')
                """, (ident, started.isoformat(), cost))
            db.executemany("INSERT INTO public_request_usage VALUES ('2026-12-10',?,?,?)", [
                ("sec:0001234567", 2, 500), ("sec:0002345678", 1, 600), ("private-label", 1, 5)])
        def load(month):
            return self.client.get(ROOT + "/usage", params={"month": month})
        current = load("2026-12").raise_for_status()
        self.assertEqual(current.headers["cache-control"], "no-store")
        self.assertNotIn("private", current.text)
        for text in ("0001234567", "secret-token", "美国国债", "E1", "https://"):
            self.assertNotIn(text, current.text)
        rows = {row["model"]: row for row in current.json()["models"]}
        self.assertEqual(len(rows), 2)
        ok = rows["provider/model, vendor/another"]
        self.assertEqual((ok["calls"], ok["inputTokens"], ok["outputTokens"]), (1, 1024, 123))
        self.assertEqual((rows[None]["calls"], rows[None]["unpriced"], rows[None]["overLimit"]), (2, 1, 1))
        self.assertEqual((rows[None]["reservedUsd"], rows[None]["estimatedUsd"]), (.245, .145))
        errors, saved = current.json()["topics"]
        self.assertEqual((errors["outcome"], errors["focus"], errors["calls"]), ("timeout", None, 2))
        self.assertEqual((saved["outcome"], saved["focus"], saved["calls"]), ("saved", "curve", 1))
        self.assertEqual(saved["incompleteCache"], 1)
        self.assertIsNone(saved["cacheReadTokens"])
        self.assertIsNone(saved["cacheWriteTokens"])
        self.assertIsNone(errors["inputTokens"])
        for key in ("calls", "successes", "unpriced", "reservedUsd", "estimatedUsd", "inputTokens", "overLimit"):
            self.assertAlmostEqual(sum(r[key] or 0 for r in rows.values()), (errors[key] or 0) + saved[key])
        self.assertEqual(current.json()["sources"][0], {"source": "sec", "requests": 3, "bytesRead": 1100})
        self.assertEqual(load("2026-11").json()["models"][0]["estimatedUsd"], .002)
        self.assertEqual(load("2026-13").status_code, 422)
        self.assertEqual(load("2027-01").status_code, 422)
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            self.assertEqual(load("2026-12").json(), {"month": "2026-12", "models": [], "sources": [], "topics": []})
        self.invoke.assert_called_once()

    def test_unusable_reply_keeps_only_meter_fields_and_never_publishes_a_report(self):
        view = self.post("refresh").raise_for_status().json()
        invalid = result(usage={"input_tokens": 190, "output_tokens": 93, "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": "bad", "note": "raw-private"})
        invalid["structured_output"]["counterpoint"] = {"text": "raw-private", "refs": ["E99"]}
        self.invoke.return_value = invalid
        self.assertEqual(self.post("analyze", packetId=view["packetId"]).json()["detail"], "claude_invalid_citations")
        self.assertEqual(self.client.get(ROOT + "/history").json(), [])
        with self.store.connect() as db:
            packet, raw = db.execute("SELECT packet,result FROM claude_research_call").fetchone()
            self.assertIsNone(packet)
            self.assertNotIn("raw-private", raw)
        audit = self.client.get(ROOT + "/usage?month=2026-12").raise_for_status().json()
        self.assertEqual(len(audit["topics"]), 1)
        failed = audit["topics"][0]
        self.assertEqual((failed["focus"], failed["outcome"], failed["successes"]), ("curve", "citations", 0))
        self.assertEqual((failed["inputTokens"], failed["outputTokens"], failed["estimatedUsd"]), (190, 93, .02416))
        self.assertEqual((failed["cacheReadTokens"], failed["cacheWriteTokens"]), (0, None))
        self.assertEqual(audit["models"][0]["model"], "vendor/actual-model")
        for updates in ({"model": "url x"}, {"inputs": True}, {"unknown": "raw-private"}, {"outputs": -1}):
            with self.store.connect() as db:
                db.execute("UPDATE claude_research_call SET result=?", (json.dumps({**json.loads(raw), **updates}),))
            audit = self.client.get(ROOT + "/usage?month=2026-12").raise_for_status().json()
            self.assertIsNone(audit["topics"][0]["focus"])
            self.assertIsNone(audit["models"][0]["model"])
            self.assertEqual(audit["topics"][0]["estimatedUsd"], .02416)

    def test_topic_costs_expose_only_known_failures_and_cache_counters(self):
        view = self.post("refresh").raise_for_status().json()
        self.invoke.return_value = result(usage={"input_tokens": 190, "output_tokens": 93,
                                                 "cache_read_input_tokens": 300, "cache_creation_input_tokens": 0})
        self.post("analyze", packetId=view["packetId"]).raise_for_status()
        with self.store.connect() as db:
            for i, state in enumerate(("running", "running", "private-note")):
                db.execute("""
                    INSERT INTO claude_research_call (id,started,state,reserved_micros,cache_key)
                    VALUES (?,?,?,100000,'private-key')
                """, (str(i), (NOW - timedelta(hours=i)).isoformat(), state))
        def read():
            reply = self.client.get(ROOT + "/usage?month=2026-12").raise_for_status()
            self.assertNotIn("private", reply.text)
            return {row["outcome"]: row for row in reply.json()["topics"]}
        rows = read()
        self.assertEqual(set(rows), {"saved", "pending", "expired", "other"})
        saved = rows["saved"]
        self.assertEqual((saved["cacheReadTokens"], saved["cacheWriteTokens"], saved["incompleteCache"]), (300, 0, 0))
        with self.store.connect() as db:
            db.execute("UPDATE claude_research_call SET result='broken' WHERE state='ok'")
        unreadable = read()["unreadable"]
        self.assertIsNone(unreadable["focus"])
        self.assertEqual(unreadable["estimatedUsd"], .02416)

    def test_history_filters_across_pages_and_uses_id_to_resolve_timestamps(self):
        view = self.post("refresh").raise_for_status().json()
        item = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        with self.store.connect() as db:
            for i in range(32):
                key = f"archived-{i:02}"
                started = NOW + timedelta(minutes=1)
                packet = PACKET.model_copy(update={"subject": "XNAS:AAPL" if i % 2 else "XNAS:MSFT", "focus": "quality"})
                db.execute("""
                    INSERT INTO claude_research_call(id,started,cache_key,state,reserved_micros,result,packet)
                    VALUES (?,?,?,'ok',?,?,?)
                """, (key, started.isoformat(), key, 100000,
                      json.dumps({**item, "createdAt": started.isoformat(), "id": key}), packet.model_dump_json()))
        def find(**params):
            rows = self.client.get(ROOT + "/history", params=params).raise_for_status().json()
            return [r["id"] for r in rows]
        self.assertEqual(find(), [f"archived-{i:02}" for i in range(31, 1, -1)])
        self.assertEqual(find(before="archived-02"), ["archived-01", "archived-00", item["id"]])
        self.assertEqual(find(focus="curve", limit=1), [item["id"]])
        self.assertEqual(find(instrument="XNAS:MSFT", focus="quality", limit=2), ["archived-30", "archived-28"])
        self.assertEqual(find(before="missing"), [])
        self.invoke.assert_called_once()

    def test_damaged_archived_citation_or_result_prevents_duplicate_spend(self):
        view = self.post("refresh").raise_for_status().json()
        item = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        item["reading"]["observation"]["refs"] = ["E99"]
        for invalid in (json.dumps(item), "{"):
            with self.store.connect() as db:
                db.execute("UPDATE claude_research_call SET result=?", (invalid,))
            current = self.preview()
            self.assertFalse(current["eligible"])
            self.assertIsNone(current["cached"])
            self.assertEqual(self.client.get(ROOT + "/history", params={"focus": "curve"}).json(), [])
            detail = self.client.get(ROOT + "/history/" + item["id"])
            self.assertEqual((detail.status_code, detail.json()["detail"]), (409, "claude_archive_invalid"))
            self.assertEqual(self.post("analyze", packetId=current["packetId"]).status_code, 422)
        self.invoke.assert_called_once()

    def test_refresh_between_confirmation_and_reservation_aborts_without_charge(self):
        view = self.post("refresh").raise_for_status().json()

        def racing_update(*args, **kwargs):
            with self.store.connect() as db:
                db.execute("UPDATE public_research_feed SET state='refreshing' WHERE source_key='treasury'")
            return analyze(*args, **kwargs)

        with patch("backend.research_claude_api.analyze", side_effect=racing_update):
            response = self.post("analyze", packetId=view["packetId"])
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "claude_packet_changed"))
        pending = self.preview()
        self.assertFalse(pending["eligible"])
        self.assertEqual(pending["packet"], view["packet"])
        self.assertEqual(self.post("analyze", packetId=view["packetId"]).status_code, 422)
        self.assertEqual(pending["budget"]["reservedUsd"], 0)
        self.invoke.assert_not_called()
        self.now += timedelta(hours=6)
        self.assertTrue(self.preview()["refreshable"])
        self.assertEqual(self.preview()["feedState"], "unavailable")

    def test_corrupt_feed_does_not_bypass_cooldown_and_can_be_repaired(self):
        view = self.post("refresh").raise_for_status().json()
        with self.store.connect() as db:
            db.execute("UPDATE public_research_feed SET data='{'")
        broken = self.post("refresh").raise_for_status().json()
        self.assertEqual(broken["feedState"], "unavailable")
        self.assertFalse(broken["eligible"] or broken["refreshable"])
        self.assertIsNone(broken["fetchedAt"])
        self.fetch.assert_called_once()
        cards = self.client.get(ROOT + "/sources").raise_for_status().json()
        self.assertEqual(next(x for x in cards if x["provider"] == "treasury")["state"], "unavailable")
        self.now += timedelta(hours=6)
        repaired = self.post("refresh").raise_for_status().json()
        self.assertEqual(repaired["packet"], view["packet"])
        self.assertEqual(repaired["feedState"], "ok")
        self.assertIsNone(repaired["previousSync"])
        self.invoke.assert_not_called()

    def test_future_dates_never_trigger_an_invocation(self):
        view = self.post("refresh").raise_for_status().json()
        self.now -= timedelta(seconds=1)
        self.assertFalse(self.preview()["eligible"])
        self.assertEqual(self.post("analyze", packetId=view["packetId"]).status_code, 409)
        self.now = NOW
        for field in ("date", "filed", "start"):
            fact = FACT.model_copy(update={field: NOW.date() + timedelta(days=1)})
            with self.store.connect() as db:
                db.execute("UPDATE public_research_feed SET data=?",
                           (PublicBatch(facts=[fact], fingerprint="invalid").model_dump_json(),))
            invalid = self.preview()
            self.assertFalse(invalid["eligible"])
            self.assertEqual(self.post("analyze", packetId=invalid["packetId"]).status_code, 422)
        self.assertEqual(self.preview()["budget"]["reservedUsd"], 0)
        self.invoke.assert_not_called()

    def test_public_version_survives_unchanged_and_failed_downloads_without_model_calls(self):
        original = self.post("refresh").raise_for_status().json()
        self.assertIsNone(original["previousSync"])
        self.assertEqual(original["fetchedAt"], original["checkedAt"])
        previous = {"facts": original["packet"]["facts"], "fetchedAt": original["fetchedAt"]}
        for value, fingerprint in ((11, "v2"), (11, "page-footer-edited"), (None, "failed")):
            self.now += timedelta(hours=6)
            self.fetch.return_value = (None if value is None else
                                       PublicBatch(facts=[FACT.model_copy(update={"value": value})], fingerprint=fingerprint))
            view = self.post("refresh").raise_for_status().json()
            self.assertEqual(view["previousSync"], previous)
            self.assertEqual([row["value"] for row in json.loads(view["prompt"])["facts"]], [11])
            self.assertEqual(view["checkedAt"], view["fetchedAt"] if value else None)
            self.assertEqual(view["budget"]["callsToday"], 0)
        self.now += timedelta(hours=6)
        self.fetch.return_value = PublicBatch(facts=[FACT.model_copy(update={"value": 12})], fingerprint="v3")
        next_view = self.post("refresh").raise_for_status().json()
        self.assertEqual(next_view["previousSync"]["facts"], view["packet"]["facts"])
        self.assertEqual(next_view["previousSync"]["fetchedAt"], view["fetchedAt"])
        self.assertNotIn("previousSync", next_view["prompt"])
        self.invoke.assert_not_called()

    def test_demo_never_calls_external_services_or_sends_private_fields(self):
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            view = self.post("refresh").raise_for_status().json()
            self.assertTrue(view["packet"]["demo"])
            self.assertFalse(view["refreshable"])
            self.assertEqual(self.post("analyze", packetId=view["packetId"]).status_code, 422)
        self.fetch.assert_not_called()
        self.invoke.assert_not_called()

    def test_demo_cannot_read_live_history_or_costs_even_with_same_archive(self):
        view = self.post("refresh").json()
        actual = self.post("analyze", packetId=view["packetId"]).raise_for_status().json()
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            self.assertEqual(self.client.get(ROOT + "/history").json(), [])
            self.assertEqual(self.client.get(ROOT + "/history/" + actual["id"]).status_code, 404)
            data = self.preview()
            self.assertIsNone(data["budget"]["month"])
            self.assertFalse(data["budget"]["callsToday"])
            self.assertIsNone(data["cached"])

    def test_issuer_fallback_and_sec_contact_required_for_other_companies(self):
        sources = self.client.app.state.research.integrations
        with patch.object(sources, "values", new={"RICHMAN_SEC_CIKS": '{"XNAS:AMD":"2488"}'}):
            self.assertFalse(self.post("refresh", focus="quality", instrument="XNAS:AMD").json()["refreshable"])
        self.assertEqual(self.preview(focus="cash", instrument="XNAS:NVDA")["provider"], "nvidia_ir")
        self.assertEqual(self.preview(focus="quality", instrument="XNAS:MU")["provider"], "micron_ir")
        self.fetch.assert_not_called()
        apple = self.preview(focus="quality", instrument="XNAS:AAPL")
        self.assertEqual(apple["provider"], "apple_ir")
        msft = self.preview(focus="quality", instrument="XNAS:MSFT")
        self.assertEqual(msft["provider"], "microsoft_ir")
        self.assertTrue(msft["refreshable"])
        self.invoke.assert_not_called()

    def test_statement_requires_latest_coherent_period_before_spending(self):
        def line(label, basis="全年", **changes):
            return FACT.model_copy(update={"source": "apple_ir", "unit": "USD", "label": label,
                                           "basis": f"苹果公告 · {basis} · 未审计",
                                           "url": "https://www.apple.com/ir", **changes})

        request = {"focus": "cash", "instrument": "XNAS:AAPL"}
        ocf = line("经营现金流")
        capex = line("购置固定资产支出")
        for partial in (line("净利润", "单季"), line("净利润", date=date(2025, 12, 16)),
                        line("净利润", url="https://www.apple.com/another")):
            self.fetch.return_value = PublicBatch(facts=[ocf, capex, partial], fingerprint="partial")
            view = self.post("refresh", **request).raise_for_status().json()
            self.assertFalse(view["eligible"])
            self.assertTrue(any("暂停模型研判" in note for note in view["notices"]))
            self.assertEqual(len(view["packet"]["facts"]), 3)
            self.assertEqual(self.post("analyze", **request, packetId=view["packetId"]).status_code, 422)
            self.now += timedelta(hours=73)
        self.fetch.return_value = PublicBatch(facts=[ocf, capex, line("净利润")], fingerprint="complete")
        self.assertTrue(self.post("refresh", **request).raise_for_status().json()["eligible"])
        self.assertFalse(self.preview(focus="quality", instrument="XNAS:AAPL")["eligible"])
        self.invoke.assert_not_called()

    def test_failed_invocation_is_metered_with_safe_error_code(self):
        self.invoke.side_effect = ClaudeError("claude_login_required")
        packet = self.post("refresh").json()["packetId"]
        for _ in range(2):
            response = self.post("analyze", packetId=packet)
            self.assertEqual((response.status_code, response.json()), (503, {"detail": "claude_login_required"}))
            replay = self.post("analyze", packetId=packet)
            self.assertEqual((replay.status_code, replay.json()["detail"]), (409, "claude_packet_changed"))
            updated = self.preview()
            self.assertIn("费用未知", str(updated["notices"]))
            self.assertNotEqual(updated["packetId"], packet)
            packet = updated["packetId"]
        self.assertEqual(self.post("analyze", packetId=packet).status_code, 429)
        self.assertEqual(self.preview()["budget"]["failedToday"], 2)
        self.assertEqual(self.invoke.call_count, 2)

    def test_midnight_requires_new_consent_but_not_a_new_model_reading(self):
        self.now = NOW.replace(hour=23, minute=59, second=59)
        token = self.post("refresh").raise_for_status().json()["packetId"]
        self.now += timedelta(seconds=1)
        self.assertEqual(self.post("analyze", packetId=token).json()["detail"], "claude_packet_changed")
        self.invoke.assert_not_called()
        new = self.preview()
        self.assertEqual(new["budget"]["callsToday"], 0)
        saved = self.post("analyze", packetId=new["packetId"]).raise_for_status().json()
        self.now += timedelta(days=1)
        view = self.preview()
        self.assertEqual(view["cached"]["id"], saved["id"])
        self.assertEqual(view["budget"]["callsToday"], 0)
        self.invoke.assert_called_once()

    def test_lost_response_between_preview_and_reservation_cannot_charge_a_second_time(self):
        view = self.post("refresh").raise_for_status().json()
        self.invoke.side_effect = ClaudeError("claude_timeout", 17300)

        def rival(*args, **kwargs):
            with self.assertRaisesRegex(ClaudeError, "claude_timeout"):
                analyze(*args, **kwargs)
            return analyze(*args, **kwargs)

        with patch("backend.research_claude_api.analyze", side_effect=rival):
            response = self.post("analyze", packetId=view["packetId"])
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "claude_packet_changed"))
        retry = self.preview()
        self.assertIn("0.017300", str(retry["notices"]))
        self.assertEqual(retry["budget"]["reservedUsd"], .1)
        self.invoke.assert_called_once()
        self.invoke.side_effect = None
        saved = self.post("analyze", packetId=retry["packetId"]).raise_for_status().json()
        self.assertEqual(self.post("analyze", packetId=retry["packetId"]).json()["id"], saved["id"])
        self.assertEqual(self.invoke.call_count, 2)
        self.assertNotIn("上次相同研判", str(self.preview()["notices"]))
