from datetime import UTC, date, datetime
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
            "RICHMAN_DATA_MODE": "live",
        }, clear=True))

    def test_feature_startup_flags_are_removed(self):
        for flag in ("--company-agent", "--claude-gateway", "--claude-model", "--claude-acp-command",
                     "--claude-acp-args", "--autopilot", "--with-personal"):
            with self.subTest(flag=flag), patch.object(start_local, "serve") as serve, \
                    patch("sys.argv", ["start_local.py", flag, "value"] if flag.endswith(("model", "command", "args"))
                         else ["start_local.py", flag]), self.assertRaises(SystemExit):
                start_local.main()
                serve.assert_not_called()

    def test_plain_launcher_does_not_select_features(self):
        with patch.object(start_local, "serve") as serve, patch("sys.argv", ["start_local.py"]):
            start_local.main()
            serve.assert_called_once()
            self.assertEqual(serve.call_args.args[2:], ("真实行情",))
            self.assertEqual(serve.call_args.kwargs, {})
            self.assertEqual(os.environ["RICHMAN_RESEARCH_DB"], str(self.personal))
            self.assertEqual(os.environ["RICHMAN_PUBLIC_RESEARCH_DB"], str(self.public))

    def test_research_demo_uses_an_isolated_archive_and_drops_live_settings(self):
        os.environ.update(RICHMAN_LOCAL_MODEL="real", RICHMAN_AGENT_ADMIN_TOKEN="private", OPENAI_API_KEY="live")
        argv = ["start_local.py", "--research-demo", "--api-port", "18076", "--port", "15176"]
        with patch.object(start_local, "serve") as serve, patch("sys.argv", argv):
            start_local.main()
        serve.assert_called_once()
        self.assertEqual(serve.call_args.args[:2], (18076, 15176))
        self.assertEqual(serve.call_args.args[3], "/agents#agent-automation")
        self.assertEqual(serve.call_args.kwargs, {"research_demo": True})
        self.assertEqual(os.environ["RICHMAN_DATA_MODE"], "demo")
        self.assertNotEqual(os.environ["RICHMAN_RESEARCH_DB"], str(self.personal))
        for key in ("RICHMAN_LOCAL_MODEL", "RICHMAN_PUBLIC_RESEARCH_DB", "RICHMAN_AGENT_ADMIN_TOKEN", "OPENAI_API_KEY"):
            self.assertNotIn(key, os.environ)
        self.assertFalse(self.personal.exists())
        self.assertFalse(self.public.exists())
        for mode in ("--sample", "--demo"):
            with self.subTest(mode=mode), patch("sys.argv", [*argv, mode]), self.assertRaises(SystemExit):
                start_local.main()

    def test_launcher_keeps_a_private_build_until_both_servers_exit(self):
        vite = self.folder / "frontend/node_modules/vite/bin/vite.js"
        vite.parent.mkdir(parents=True)
        vite.touch()
        builds = []

        def build(command, *, cwd):
            self.assertEqual(cwd, self.folder / "frontend")
            self.assertEqual(command[2], "build")
            bundle = Path(command[command.index("--outDir") + 1])
            builds.append(bundle)
            self.assertNotEqual(bundle, cwd / "dist")
            bundle.mkdir()
            (bundle / "index.html").touch()
            return start_local.subprocess.CompletedProcess(command, 0)

        def ready(url, processes):
            self.assertTrue((builds[0] / "index.html").is_file())
            if len(processes) == 2:
                raise KeyboardInterrupt

        with patch.object(start_local, "ROOT", self.folder), patch.object(start_local.shutil, "which", return_value="node"), \
                patch.object(start_local.socket, "socket"), patch.object(start_local.subprocess, "run", side_effect=build), \
                patch.object(start_local.subprocess, "Popen") as launch, patch.object(start_local, "wait_for", side_effect=ready):
            with self.assertRaises(KeyboardInterrupt):
                start_local.serve(8001, 5174, "真实行情")
            self.assertEqual(launch.call_count, 2)
            command = launch.call_args.args[0]
            self.assertEqual(command[2:5], ["preview", str(builds[0].parent), "--config"])
            self.assertEqual(Path(command[5]), self.folder / "frontend/vite.config.ts")
            self.assertEqual(launch.call_args.kwargs["env"]["RICHMAN_API_TARGET"], "http://127.0.0.1:8001")
            self.assertFalse(builds[0].exists())

    def test_launcher_does_not_start_backend_if_frontend_build_fails(self):
        vite = self.folder / "frontend/node_modules/vite/bin/vite.js"
        vite.parent.mkdir(parents=True)
        vite.touch()
        with patch.object(start_local, "ROOT", self.folder), patch.object(start_local.shutil, "which", return_value="node"), \
                patch.object(start_local.socket, "socket"), patch.object(start_local.subprocess, "run") as build, \
                patch.object(start_local.subprocess, "Popen") as launch:
            build.return_value.returncode = 1
            with self.assertRaisesRegex(SystemExit, "前端构建失败"):
                start_local.serve(8001, 5174, "真实行情")
            launch.assert_not_called()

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
        self.enterContext(patch.object(ClaudeConfig, "from_settings", return_value=config))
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
