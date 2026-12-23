"""Opt-in: run the installed Claude Code against a synthetic, local Messages endpoint."""

from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from itertools import combinations
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
from threading import Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from backend.research_claude import ClaudeError, ClaudeReading, SYSTEM, _validate_citations, analyze, budget
from backend.research_public_packets import TOPICS, public_packet
from backend.research_store import ResearchStore
from backend.research_usage import usage_detail
from backend.tests.test_research_claude import CONFIG, NOW, PACKET, result


MODEL = "local/fixed-fixture"
READING = result()["structured_output"]


def messages(valid, reading=READING):
    start = dict(id="msg_local", type="message", role="assistant", model=MODEL, content=[],
                 stop_reason=None, stop_sequence=None, usage={"input_tokens": 100, "output_tokens": 1})
    block = dict(type="tool_use", id="toolu_first", name="StructuredOutput", input={})
    delta = dict(type="input_json_delta", partial_json=json.dumps(reading if valid else {"bad": True}))
    events = [
        dict(type="message_start", message=start),
        dict(type="content_block_start", index=0, content_block=block),
        dict(type="content_block_delta", index=0, delta=delta),
        dict(type="content_block_stop", index=0),
        dict(type="message_delta", delta=dict(stop_reason="tool_use", stop_sequence=None), usage=dict(output_tokens=70)),
        dict(type="message_stop"),
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        if size > 65536 or self.path.split("?")[0] != "/v1/messages":
            self.send_error(400)
            return
        self.server.requests.append(json.loads(self.rfile.read(size)))
        if self.server.mode == "throttle" or len(self.server.requests) > 1:
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "1")
            body = b'{"type":"error","error":{"type":"rate_limit_error","message":"loopback"}}'
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            body = messages(self.server.mode == "ok", self.server.reading)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@skipUnless(os.getenv("RICHMAN_TEST_CLAUDE_CLI") == "1", "set RICHMAN_TEST_CLAUDE_CLI=1 for local CLI capture")
class ClaudeAcceptanceTest(TestCase):
    def setUp(self):
        self.server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        self.server.requests = []
        self.server.reading = READING
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.config = replace(CONFIG, executable=shutil.which("claude"), model=MODEL, provider_env={
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:" + str(self.server.server_port),
            "ANTHROPIC_AUTH_TOKEN": "loopback-only-test",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": MODEL,
        })
        self.assertIsNotNone(self.config.executable)
        self.enterContext(patch.dict(os.environ, {"OPENAI_API_KEY": "not-for-claude-test-value"}))
        self.enterContext(patch("backend.research_claude.TIMEOUT", 20))

    def check_request(self, packet=PACKET, now=NOW, store=None):
        self.assertEqual(len(self.server.requests), 1)
        body = self.server.requests[0]
        # Never include the raw capture, local home directory or working tree in test failures.
        text = json.dumps(body, ensure_ascii=False)
        for marker in (str(Path.home()), str(Path.cwd()), "not-for-claude-test-value", *(f.url for f in packet.facts if f.url)):
            self.assertFalse(marker in text)
        self.assertTrue(any(packet.prompt() in str(m["content"]) for m in body["messages"] if m["role"] == "user"))
        self.assertTrue(SYSTEM in text)
        self.assertEqual(body["model"], MODEL)
        # Claude Code selects its own provider-specific output window.
        self.assertNotEqual(body.get("max_tokens"), 1200)
        self.assertLessEqual({tool["name"] for tool in body["tools"]}, {"StructuredOutput", "DeferredToolPlaceholder"})
        with (store or self.store).connect() as db:
            usage = budget(db, self.config, now)
        self.assertEqual((usage.callsToday, usage.reservedUsd), (1, 0.1))

    def test_autonomous_company_schema_and_isolation(self):
        from backend.company_agent import _gateway
        from backend.company_study import INSTRUCTIONS, materials
        from backend.tests.test_company import AI, statement

        self.server.mode = "ok"
        self.server.reading = AI
        items, _, _, _ = materials([statement()], [], [], [], [], NOW.date())
        payload = {"symbol": "AAPL", "date": NOW.date().isoformat(),
                   "evidence": [c.model_dump(mode="json", exclude={"url"}) | {"url": None} for c in items]}
        result = _gateway(self.store, self.config, NOW, payload)
        self.assertEqual(result.nextDays, 14)
        self.assertEqual(len(self.server.requests), 1)
        body = self.server.requests[0]
        text = json.dumps(body, ensure_ascii=False)
        for marker in (str(Path.home()), str(Path.cwd()), "not-for-claude-test-value", "example.org"):
            self.assertFalse(marker in text)
        self.assertTrue(INSTRUCTIONS.splitlines()[0] in text)
        self.assertEqual(body["model"], MODEL)
        self.assertLessEqual({tool["name"] for tool in body["tools"]}, {"StructuredOutput", "DeferredToolPlaceholder"})
        with self.store.connect() as db:
            usage = budget(db, self.config, NOW)
        self.assertEqual((usage.callsToday, usage.successesToday, usage.reservedUsd), (1, 1, 0.1))

    def test_autonomous_grid_reading_uses_only_public_fields(self):
        from backend.research_radar import tick
        from backend.research_radar_feeds import Digest, _store
        from backend.research_radar_signals import electricity
        from backend.research_radar_store import policy, update_policy
        from backend.tests.test_research_grid import NOW as end, series, load_signal, HOUR

        self.server.mode = "ok"
        self.server.reading = {**READING, "observation": {"text": "需核对偏差。", "refs": ["E9", "E10", "E12"]}}
        grid = load_signal(series(), end)
        with self.store.connect() as db:
            _store(db, "grid", end, "ok", 4 * HOUR, Digest(grid=grid))
            current = policy(db)
        update_policy(self.store, current.model_copy(update={"dailyRequests": 0}))
        self.assertEqual(tick(self.store, lambda: end, config=self.config), "ready")
        self.assertIsNone(tick(self.store, lambda: end + HOUR, config=self.config))
        self.check_request(electricity(grid).packet, end)

    def test_single_turn_and_cached_reopen(self):
        self.server.mode = "ok"
        reading = analyze(self.store, self.config, PACKET, NOW)
        self.assertEqual(reading.model, MODEL)
        self.assertEqual(reading.reading.model_dump(), READING)
        self.assertTrue(analyze(self.store, self.config, PACKET, NOW).cached)
        self.check_request()

    def test_no_retry_when_throttled(self):
        self.server.mode = "throttle"
        with self.assertRaises(ClaudeError):
            analyze(self.store, self.config, PACKET, NOW)
        self.check_request()

    def test_no_retry_on_invalid_structure(self):
        self.server.mode = "malformed"
        with self.assertRaisesRegex(ClaudeError, "^claude_invalid_response$"):
            analyze(self.store, self.config, PACKET, NOW)
        self.check_request()
        with self.store.connect() as db:
            audit = usage_detail(db, NOW.date().replace(day=1), NOW)
        self.assertEqual(len(audit.topics), 1)
        self.assertEqual((audit.topics[0].focus, audit.topics[0].outcome), ("curve", "invalid"))
        self.assertEqual((audit.models[0].model, audit.models[0].successes), (MODEL, 0))

    @skipUnless(os.getenv("RICHMAN_TEST_PUBLIC_ARCHIVE"), "opt in with a complete public archive path")
    def test_all_public_packets_through_local_cli(self):
        """Replay only fixed public projections, never recorded prompts, user questions or responses."""
        path = Path(os.environ["RICHMAN_TEST_PUBLIC_ARCHIVE"]).expanduser()
        self.assertTrue(path.is_file(), "missing public archive")
        now = datetime.now(UTC)
        archive = ResearchStore(path, read_only=True)
        self.addCleanup(archive.close)
        self.server.mode = "ok"
        for topic in TOPICS:
            with self.subTest(topic=topic), closing(ResearchStore()) as store:
                state, packet = public_packet(archive, topic, now)
                self.assertEqual(state, "ok")
                self.assertIsNotNone(packet)
                self.assertFalse(packet.demo)
                self.assertFalse(packet.evidence_issue(now))
                self.server.reading = synthetic_reading(packet)
                self.server.requests.clear()
                first = analyze(store, self.config, packet, now)
                second = analyze(store, self.config, packet, now)
                self.assertEqual(first.model, MODEL)
                self.assertEqual(first.reading.model_dump(), self.server.reading)
                self.assertFalse(first.cached)
                self.assertTrue(second.cached)
                self.assertEqual(first.id, second.id)
                self.check_request(packet, now, store)


def synthetic_reading(packet):
    # Pick a minimal valid example for the loopback response. Source availability
    # can change the order and number of public rows between reporting periods.
    example = result()["structured_output"]
    fixed = {"policyPath": (7, 8, 9, 10, 11, 12), "workingCapital": (6, 7, 20, 21)}
    if packet.focus in fixed:
        example["observation"]["refs"] = [f"E{i}" for i in fixed[packet.focus]]
        return example
    refs = [row["ref"] for row in packet.public_rows()]
    for size in range(1, 5 if packet.focus == "etf" else 4):
        for combo in combinations(refs, size):
            example["observation"]["refs"] = list(combo)
            try:
                _validate_citations(ClaudeReading.model_validate(example), packet)
            except ClaudeError:
                continue
            return example
    raise AssertionError("no usable citation fixture")
