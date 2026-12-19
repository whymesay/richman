from contextlib import redirect_stderr
from datetime import UTC, date, datetime
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app, create_app_from_env
from backend.demo import DemoUsEquityProvider
from backend.research_claude import ClaudeConfig
from backend.research_claude_api import _board_plan
from backend.research_public import PublicBatch, PublicFact, cached_feed, refresh_feed
from backend.research_store import ResearchStore
from scripts import start_local


NOW = datetime(2026, 12, 18, 14, tzinfo=UTC)
ROOT = "/api/v1/research/claude"
HEADERS = {"X-Richman-Action": "research", "Origin": "http://127.0.0.1:5173"}


class PublicIsolationTest(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.personal = self.folder / "personal.sqlite3"
        self.public = self.folder / "public.sqlite3"
        self.enterContext(patch.dict(os.environ, {
            "RICHMAN_RESEARCH_DB": str(self.personal), "RICHMAN_PUBLIC_RESEARCH_DB": str(self.public),
            "RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
        }, clear=True))

    def test_launch_flags_and_explicit_personal_separation(self):
        with patch.object(start_local, "serve") as serve, patch("sys.argv", ["start_local.py", "--claude-gateway",
                                                                         "--with-personal"]):
            start_local.main()
            serve.assert_called_once()
            self.assertEqual(serve.call_args.kwargs["workspace"], "paired")
            self.assertEqual(os.environ["RICHMAN_RESEARCH_AUTO"], "0")
            self.assertEqual(os.environ["RICHMAN_RESEARCH_DB"], str(self.personal))
            self.assertEqual(os.environ["RICHMAN_PUBLIC_RESEARCH_DB"], str(self.public))
            self.assertFalse(self.personal.exists())
            self.assertFalse(self.public.exists())
            os.environ["RICHMAN_RESEARCH_DB"] = str(self.public)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                start_local.main()
        with patch("sys.argv", ["start_local.py", "--with-personal"]), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            start_local.main()

    def test_public_only_launcher_never_uses_an_inherited_personal_path(self):
        with patch.object(start_local, "serve") as serve, patch("sys.argv", ["start_local.py", "--claude-gateway"]):
            start_local.main()
            self.assertEqual(serve.call_args.kwargs["workspace"], "public")
            self.assertEqual(os.environ["RICHMAN_RESEARCH_DB"], str(self.public))
            self.assertEqual(os.environ["RICHMAN_PUBLIC_RESEARCH_DB"], str(self.public))
            os.environ.pop("RICHMAN_PUBLIC_RESEARCH_DB")
            os.environ["RICHMAN_RESEARCH_DB"] = str(self.personal)
            start_local.main()
            default = str(Path.home() / ".cache/richman/research-public.sqlite3")
            self.assertEqual(os.environ["RICHMAN_RESEARCH_DB"], default)
            self.assertEqual(os.environ["RICHMAN_PUBLIC_RESEARCH_DB"], default)
            self.assertFalse(self.personal.exists())

    def test_two_modes_do_not_share_a_hard_link_to_a_single_ledger(self):
        self.personal.touch()
        self.public.hardlink_to(self.personal)
        with patch.object(start_local, "serve") as serve, redirect_stderr(StringIO()), patch(
                "sys.argv", ["start_local.py", "--claude-gateway", "--with-personal"]):
            with self.assertRaises(SystemExit):
                start_local.main()
            serve.assert_not_called()

    def test_explicit_public_store_is_ignored_in_demo(self):
        with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "demo"}):
            app = create_app_from_env()
            with TestClient(app) as client:
                engine = app.state.research
                self.assertIs(engine.store, engine.public_store)
                self.assertEqual(client.get(ROOT + "/history").json(), [])
                self.assertFalse(self.public.exists())

    def test_shared_database_does_not_fall_back_to_general_report_for_missing_inflation(self):
        store = ResearchStore(self.public)
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        with TestClient(app) as browser, patch.object(store, "latest", side_effect=AssertionError):
            preview = browser.get(ROOT + "/preview?focus=inflation").raise_for_status().json()
            self.assertEqual(preview["packet"]["facts"], [])
            self.assertFalse(preview["eligible"])
            board = browser.get(ROOT + "/board").raise_for_status().json()
            self.assertNotIn("macro", board["mcpChecks"])
            self.assertEqual(next(t["state"] for t in board["topics"] if t["id"] == "inflation"), "missing")

    def test_board_retries_a_wal_commit_once_and_never_returns_a_mixed_plan(self):
        public = ResearchStore(self.public)
        fact = PublicFact(label="美债期限利差", source="treasury", basis="10 年减 2 年", date=date(2026, 12, 17),
                          value=31, unit="bp", url="https://home.treasury.gov/")
        with patch("backend.research_public.fetch_public", return_value=PublicBatch(facts=[fact], fingerprint="test")):
            refresh_feed(public, "treasury", NOW)
        app = create_app(provider=DemoUsEquityProvider(), research_store=ResearchStore(self.personal),
                         public_research_store=public)
        app.state.research.now = lambda: NOW
        writes = 0
        attempts = []

        def during_read(engine, choices, views, now, batch):
            nonlocal writes
            attempts.append(views["curve"].packet.facts[0].value)
            if writes:
                writes -= 1
                with public.connect() as db:
                    db.execute("""UPDATE public_research_feed SET data=json_set(data, '$.facts[0].value',
                        json_extract(data, '$.facts[0].value') + 1) WHERE source_key='treasury'""")
                    db.execute("INSERT OR REPLACE INTO public_request_usage VALUES('2026-12-18','treasury',4,3000)")
            return _board_plan(engine, choices, views, now, batch)

        with TestClient(app) as browser, patch("backend.research_claude_api._board_plan", side_effect=during_read):
            writes = 1
            result = browser.get(ROOT + "/board").raise_for_status().json()
            self.assertEqual(attempts, [31, 32])
            self.assertTrue(result["consistent"])
            self.assertEqual(next(t for t in result["topics"] if t["id"] == "curve")["packet"]["facts"][0]["value"], 32)
            self.assertEqual(result["plan"]["remainingRequests"], 20)
            attempts.clear()
            writes = 2
            result = browser.get(ROOT + "/board").raise_for_status().json()
            self.assertEqual(attempts, [32, 33])
            self.assertFalse(result["consistent"])
            self.assertEqual(result["topics"], [])
            self.assertIsNone(result["plan"])
            self.assertEqual(result["mcpChecks"], {})
            attempts.clear()
            with patch.object(public, "_connect", wraps=public._connect) as connections:
                self.assertTrue(browser.get(ROOT + "/board").raise_for_status().json()["consistent"])
                self.assertEqual(connections.call_count, 1)
            self.assertEqual(attempts, [34])

    def test_new_calls_and_history_follow_public_store_and_reopen_across_apps(self):
        personal = ResearchStore(self.personal)
        public = ResearchStore(self.public)
        private = PublicFact(label="美债期限利差", source="treasury", basis="10 年减 2 年", date=date(2026, 12, 17),
                             value=999, unit="bp", url="https://example.org/private")
        with patch("backend.research_public.fetch_public", return_value=PublicBatch(facts=[private], fingerprint="private")):
            refresh_feed(personal, "treasury", NOW)
        actual = private.model_copy(update={"value": 10, "url": "https://home.treasury.gov/"})
        app = create_app(provider=DemoUsEquityProvider(), research_store=personal, public_research_store=public)
        app.state.research.now = lambda: NOW
        config = ClaudeConfig("/mock/claude", True, 100000, 100000)
        self.enterContext(patch.object(ClaudeConfig, "from_env", return_value=config))
        text = {"text": "查阅公开观测。", "refs": ["E1"]}
        invoke = self.enterContext(patch("backend.research_claude._invoke", return_value={
            "total_cost_usd": .03, "modelUsage": {"mock/actual": {}},
            "structured_output": {"observation": text, "counterpoint": text, "nextCheck": text},
        }))
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1200)) as browser:
            self.assertFalse(browser.get(ROOT + "/preview").json()["eligible"])
            with patch.object(personal, "latest", side_effect=AssertionError):
                self.assertFalse(browser.get(ROOT + "/preview?focus=inflation").json()["eligible"])
            with patch("backend.research_public.fetch_public", return_value=PublicBatch(facts=[actual], fingerprint="official")):
                preview = browser.post(ROOT + "/refresh", json={}, headers=HEADERS).raise_for_status().json()
            self.assertEqual(preview["packet"]["facts"][0]["value"], 10)
            result = browser.post(ROOT + "/analyze", json={"packetId": preview["packetId"]},
                                  headers=HEADERS).raise_for_status().json()
            self.assertNotIn("999", invoke.call_args.args[1])
            self.assertNotIn("private", invoke.call_args.args[1])
            with personal.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM claude_research_call").fetchone()[0], 0)
            self.assertEqual(cached_feed(personal, "treasury").batch.facts, [private])
        app = create_app(provider=DemoUsEquityProvider(), research_store=ResearchStore(self.public))
        app.state.research.now = lambda: NOW
        with TestClient(app) as client:
            self.assertEqual(client.get(ROOT + "/history").json()[0]["id"], result["id"])
            reopened = client.get(ROOT + "/preview").json()
            self.assertEqual(reopened["budget"]["callsToday"], 1)
            self.assertEqual(reopened["cached"]["id"], result["id"])
            invoke.assert_called_once()
