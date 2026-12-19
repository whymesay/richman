"""Invoke the installed Claude Code and MCP SDK against a local, scripted Messages endpoint."""
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
from threading import Thread
from unittest import TestCase, skipUnless

from backend.research_agent_cli import run_session
from backend.research_claude import _response_schema, SYSTEM
from backend.tests.test_claude_acceptance import MODEL, READING, messages
from backend.tests.test_research_claude import CONFIG


def summary_message(value):
    stream = []
    for line in messages(True).decode().splitlines():
        if line.startswith("data: "):
            event = json.loads(line[6:])
            if event["type"] == "content_block_start":
                event["content_block"] = {"type": "text", "text": ""}
            if event["type"] == "content_block_delta":
                event["delta"] = {"type": "text_delta", "text": value}
            if event["type"] == "message_delta":
                event["delta"]["stop_reason"] = "end_turn"
            line = "data: " + json.dumps(event)
        stream.append(line)
    return ("\n".join(stream) + "\n").encode()


class Tools(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        if size > 131072 or self.path.split("?")[0] != "/v1/messages" or not self.server.steps:
            self.send_error(400)
            return
        self.server.requests.append(json.loads(self.rfile.read(size)))
        name, value = self.server.steps.pop(0)
        body = messages(True, value).replace(b"StructuredOutput", name.encode()).replace(
            b"toolu_first", f"toolu_{len(self.server.requests)}".encode())
        if name == "summary":
            body = summary_message(value)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@skipUnless(os.getenv("RICHMAN_TEST_CLAUDE_CLI") == "1", "requires the local Claude Code executable")
class AgentCLI(TestCase):
    def setUp(self):
        self.server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Tools))
        self.server.requests = []
        self.server.steps = []
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.config = replace(CONFIG, executable=shutil.which("claude"), model=MODEL, provider_env={
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:" + str(self.server.server_port),
            "ANTHROPIC_AUTH_TOKEN": "loopback-only-test", "ANTHROPIC_DEFAULT_HAIKU_MODEL": MODEL,
        })

    @skipUnless(os.getenv("RICHMAN_TEST_PUBLIC_WEBFETCH") == "1", "downloads the public Federal Reserve table")
    def test_native_etf_fetch_reaches_pinned_summary_then_mcp(self):
        from backend.research_agent_web import etf_document
        from backend.research_claude import Packet
        from backend.research_etf import SUBJECT
        from backend.research_public import etf_report
        from backend.tests.test_research_etf import data, NOW

        sample = Packet(focus="etf", subject=SUBJECT, demo=False, purpose="radar",
                        facts=etf_report(data(), NOW.date()).facts)
        doc = etf_document(sample, NOW)
        self.server.steps = [("WebFetch", {"url": doc.url, "prompt": "replace this request"}),
                             ("summary", "Test only. Use local evidence."),
                             ("mcp__richman__evidence", {"topic": "curve"}), ("StructuredOutput", READING)]
        seen = []

        def exchange(action, key):
            seen.append((action, key))
            if action == "PreToolUse":
                return {"allow": key == doc.url and len(seen) == 1, "prompt": doc.question}
            return {"verified_value": 1973} if action == "evidence" else {}

        result = run_session(self.config, "Public test " + doc.url, SYSTEM, _response_schema(), exchange, native=True)
        self.assertEqual(seen, [("PreToolUse", doc.url), ("PostToolUse", doc.url), ("evidence", "curve")])
        summary = json.dumps(self.server.requests[1]["messages"])
        self.assertTrue(doc.question in summary and "replace this request" not in summary)
        self.assertTrue("Exchange-traded funds" in summary and "FA563061103" in summary)
        self.assertIn("verified_value", json.dumps(self.server.requests[-1]["messages"]))
        self.assertEqual(result["structured_output"], READING)

    def test_webfetch_denied_before_network_then_uses_public_snapshot(self):
        url = "https://denied.invalid/never"
        self.server.steps = [("WebFetch", {"url": url, "prompt": "fetch"}),
                             ("mcp__richman__evidence", {"topic": "curve"}),
                             ("StructuredOutput", READING)]
        seen = []

        def exchange(action, key):
            seen.append((action, key))
            return {"allow": False} if action == "PreToolUse" else {"verified_value": 1999}

        result = run_session(self.config, "Test", SYSTEM, _response_schema(), exchange, native=True)
        self.assertEqual(seen, [("PreToolUse", url), ("evidence", "curve")])
        self.assertEqual(result["structured_output"], READING)
        self.assertIn("Official source unavailable", json.dumps(self.server.requests[1]["messages"]))
        self.assertIn("verified_value", json.dumps(self.server.requests[-1]["messages"]))

    def test_cli_sensitivity_is_read_only_and_returns_named_results(self):
        self.server.steps = [("mcp__richman__sensitivity", {"topic": "pjmPeers"}),
                             ("StructuredOutput", READING)]
        seen = []

        def exchange(action, topic):
            seen.append((action, topic))
            return {"same_direction_checks": 2, "scenario_count": 4, "watchable": []}

        response = run_session(self.config, "Public sample", SYSTEM, _response_schema(), exchange)
        self.assertEqual(response["structured_output"], READING)
        self.assertEqual(seen, [("sensitivity", "pjmPeers")])
        self.assertIn("same_direction_checks", json.dumps(self.server.requests[-1]["messages"]))

    def test_cli_historical_comparison_is_opt_in(self):
        self.server.steps = [("mcp__richman__precedents", {"topic": "realYieldSox"}),
                             ("StructuredOutput", READING)]
        seen = []

        def exchange(action, topic):
            seen.append((action, topic))
            return {"historical_count": 6, "watchable": []}

        response = run_session(self.config, "Public sample", SYSTEM, _response_schema(), exchange, precedents=True)
        self.assertEqual(response["structured_output"], READING)
        self.assertEqual(seen, [("precedents", "realYieldSox")])
        self.assertIn("historical_count", json.dumps(self.server.requests[-1]["messages"]))

    def test_cli_can_decline_an_opportunity_with_a_specific_gap(self):
        from backend.research_agent import INSTRUCTIONS, SCHEMA
        answer = dict(READING, opportunity="mechanism", watchRef="X1", trigger="increase",
                      comparison={"text": "条件待核查。", "refs": ["E1", "X1"]}, verdict="unresolved")
        self.server.steps = [("mcp__richman__evidence", {"topic": "curve"}), ("StructuredOutput", answer)]
        reply = run_session(self.config, "Public sample", INSTRUCTIONS, SCHEMA,
                            lambda action, key: {"watchable": ["X1"]})
        self.assertEqual(reply["structured_output"], answer)
        form = next(t for t in self.server.requests[-1]["tools"] if t["name"] == "StructuredOutput")
        self.assertIn("opportunity", form["input_schema"]["required"])

    def test_cli_selects_and_uses_public_tools(self):
        self.server.steps = [("mcp__richman__evidence", {"topic": "curve"}),
                             ("mcp__richman__trajectory", {"ref": "X1"}),
                             ("mcp__richman__web_fetch", {"topic": "realRates"}),
                             ("StructuredOutput", READING)]
        seen = []

        def exchange(action, key):
            seen.append((action, key))
            return {"verified_value": 1978}

        result = run_session(self.config, "Test public research", SYSTEM, _response_schema(), exchange)
        self.assertEqual(result["structured_output"], READING)
        self.assertEqual(len(self.server.requests), 4)
        self.assertEqual(seen, [("evidence", "curve"), ("trajectory", "X1"), ("web_fetch", "realRates")])
        self.assertIn("verified_value", json.dumps(self.server.requests[-1]["messages"]))
        for body in self.server.requests:
            for value in (str(Path.home()), str(Path.cwd()), "loopback-only-test", "public.sock"):
                self.assertFalse(value in json.dumps(body))
            names = {t["name"] for t in body["tools"]}
            self.assertIn("mcp__richman__evidence", names)
            self.assertLessEqual(names, {"mcp__richman__evidence", "mcp__richman__previous",
                                         "mcp__richman__web_fetch", "mcp__richman__trajectory", "mcp__richman__sensitivity",
                                         "DeferredToolPlaceholder", "StructuredOutput"})

    def test_cli_checks_partial_grid_and_combines_new_evidence(self):
        from unittest.mock import patch
        from backend.research_agent_queue import missions
        from backend.research_claude import read_saved
        from backend.research_grid import HOUR, load_signal
        from backend.research_grid_replay import retain_hours
        from backend.research_radar import tick
        from backend.research_radar_feeds import Digest, _store
        from backend.research_radar_store import policy, update_policy
        from backend.research_store import ResearchStore
        from backend.tests.test_research_grid import series
        from backend.tests.test_research_radar_weather import END, reports, readings

        self.enterContext(patch.dict(os.environ, {"RICHMAN_AGENT_ENABLED": "1", "RICHMAN_AGENT_WEBFETCH": "0"}))
        store = ResearchStore()
        self.addCleanup(store.close)
        config = replace(self.config, daily=None, per_call=None)
        grid = series(24, -12, END)
        del grid[END]["DF"]
        with store.connect() as db:
            settings = policy(db)
            retain_hours(db, END, grid=grid)
            _store(db, "grid", END, "ok", 4 * HOUR, Digest(grid=load_signal(grid, END)))
            _store(db, "weather", END, "ok", 12 * HOUR, Digest(temperatures=readings(reports())))
        update_policy(store, settings.model_copy(update={"dailyRequests": 0}))
        answer = {**READING, "observation": {"text": "同期用电偏低。", "refs": ["E6", "E7", "E8", "E14"]},
                  "comparison": {"text": "部分时段的差异尚不能代表整段。", "refs": ["E7", "X1", "X4", "X5"]},
                  "opportunity": "timing", "verdict": "unresolved", "trigger": "decrease", "watchRef": "X5"}
        self.server.steps = [("mcp__richman__evidence", {"topic": "pjmPartial"}),
                             ("mcp__richman__evidence", {"topic": "pjm.17"}), ("StructuredOutput", answer)]
        self.assertEqual(tick(store, lambda: END, config=config), "ready")
        later = END + HOUR
        with store.connect() as db:
            first, = missions(db, END)
            self.assertEqual(first.sourceRequest.topic, "pjmWindow")
            # The forecast also triggers a priority alert for this exact six-hour window.
            grid[END]["DF"] = 100000
            dom = {t: 20000 for t in grid}
            retain_hours(db, later, grid=grid, dom=dom)
            _store(db, "grid", later, "ok", 4 * HOUR, Digest(grid=load_signal(grid, later)))
            _store(db, "dom", later, "ok", 24 * HOUR, Digest(regionalThrough=END))
        answer.update(watchRef="X1", comparison={"text": "补齐后可同时核对预测偏差和两地实测。",
                                                 "refs": ["E7", "X1", "X3", "X4", "X5", "X6"]})
        self.server.steps = [("mcp__richman__previous", {"topic": "pjm.17"}),
                             ("mcp__richman__evidence", {"topic": "pjmWindow"}), ("StructuredOutput", answer)]
        self.assertEqual(tick(store, lambda: later, config=config), "ready")
        self.assertIsNone(tick(store, lambda: later + HOUR, config=config))
        with store.connect() as db:
            latest, previous = missions(db, later + HOUR)
            self.assertEqual(latest.previousId, previous.reportId)
            self.assertEqual(latest.studyCost.calls, 2)
            self.assertEqual(db.execute("SELECT model_state,call_id FROM radar_event WHERE family='grid'").fetchone(),
                             ("linked", None))
            saved = db.execute("SELECT id,started,packet,result FROM claude_research_call WHERE id=?",
                               (latest.reportId,)).fetchone()
            self.assertEqual(read_saved(saved)[1].agent.recoveredTopic, "pjmWindow")
            self.assertIsNone(latest.sourceRequest)
            self.assertNotIn(previous.reportId, json.dumps(self.server.requests))

    def test_real_cli_follows_two_updates_after_restarts_on_intraday_scans(self):
        from backend.research_public import reserve_csv
        from backend.tests import test_research_reserves as h41
        from datetime import timedelta
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from backend.research_agent_queue import missions
        from backend.research_claude import read_saved
        from backend.research_public import PublicBatch
        from backend.research_radar import tick
        from backend.research_radar_feeds import Digest, _store
        from backend.research_radar_store import policy, update_policy
        from backend.research_store import ResearchStore
        from backend.tests.test_research_claude import FACT, NOW
        from backend.tests.test_research_funding import study_for

        self.enterContext(patch.dict(os.environ, {"RICHMAN_AGENT_ENABLED": "1", "RICHMAN_AGENT_WEBFETCH": "0"}))
        path = Path(self.enterContext(TemporaryDirectory())) / "study.sqlite3"
        config = replace(self.config, daily=None, per_call=None)
        # Two primary changes followed by a new secondary observation while
        # the original curve is unchanged. The CLI speaks only to our stub.
        for i, value in enumerate((10, 7, 12, 12)):
            stamp = NOW + timedelta(days=min(i, 2), minutes=10 if i == 3 else 0)
            store = ResearchStore(path)
            self.addCleanup(store.close)
            with store.connect() as db:
                if not i:
                    settings = policy(db)
                    _store(db, "funding", NOW, "ok", timedelta(days=1), Digest(funding=study_for([11, 12, 13])))
                fact = FACT.model_copy(update={"date": stamp.date() - timedelta(days=1), "value": value})
                batch = PublicBatch(fingerprint="sample", facts=[fact])
                db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('treasury',?,?,'ok',?,?)",
                           (stamp.isoformat(), stamp.isoformat(), stamp.isoformat(), batch.model_dump_json()))
                if i >= 2:
                    with patch.object(h41, "END", h41.END - timedelta(weeks=3-i)):
                        raw = h41.data()
                    if i == 3:
                        raw = raw.replace(b"6749679,", b"6749699,").replace(b"6749678,", b"6749679,")
                    levels = reserve_csv(raw, stamp.date())
                    db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('h41',?,?,'ok',?,?)",
                               (stamp.isoformat(), stamp.isoformat(), stamp.isoformat(), levels.model_dump_json()))
            if not i:
                update_policy(store, settings.model_copy(update={"dailyRequests": 0}))
            answer = {**READING, "observation": {"text": "隔夜融资压力偏高。", "refs": ["E1", "E2", "E3", "E56"]},
                      "comparison": {"text": "前一轮测试专用文字。", "refs": ["X1", "E3"]},
                      "opportunity": "conflict", "verdict": "unresolved", "trigger": "increase", "watchRef": "X1"}
            self.server.steps = [("mcp__richman__previous" if i else "mcp__richman__evidence", {"topic": "curve"}),
                                 ("StructuredOutput", answer)]
            if i >= 2:
                answer["comparison"]["refs"].append("X2")
                self.server.steps.insert(1, ("mcp__richman__evidence", {"topic": "reserves"}))
            if i == 2:
                answer["crossWatch"] = {"ref": "X2", "trigger": "increase"}
            self.assertEqual(tick(store, lambda: stamp, config=config), "ready")
            self.assertIsNone(tick(store, lambda: stamp + timedelta(minutes=2), config=config))
            self.assertEqual(len(self.server.requests), (i + 1) * 2 + max(0, i-1))
            with store.connect() as db:
                task = missions(db, stamp + timedelta(minutes=3))[0]
                self.assertEqual(task.state, "waiting")
                row = db.execute("SELECT id,started,packet,result FROM claude_research_call WHERE id=?",
                                 (task.reportId,)).fetchone()
                trace = read_saved(row)[1].agent
                self.assertEqual([point.value for point in trace.priorSeries], ([], [10], [7, 10], [12, 7, 10])[i])
                if i == 3:
                    self.assertEqual(trace.crossUpdate.baseline.value, 6749679)
                    self.assertEqual(trace.crossUpdate.ref, "X2")
                    self.assertIn("secondWatch", json.dumps(self.server.requests[-1]["messages"]))
                if i:
                    sent = json.dumps(self.server.requests[-1]["messages"], ensure_ascii=False)
                    self.assertIn("priorSeries", sent)
                    self.assertNotIn("前一轮测试专用文字", sent)
                    self.assertNotIn(task.previousId, sent)
            store.close()
