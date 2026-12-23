import asyncio
import json
import logging
import sqlite3
from os import environ
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app, create_app_from_env
from backend.demo import demo_brief
from backend.research_agent_queue import enabled as agent_enabled
from backend.research_claude import ClaudeConfig
from backend.research_store import ResearchStore


SETTINGS = "/api/v1/research/settings"
PATH = f"{SETTINGS}/integrations"
AAPL = "/api/v1/instruments/XNAS:AAPL"
CONDITION = "0x" + "ab" * 32
MODEL = {"localModel": "fixture-model", "localModelUrl": "http://127.0.0.1:11434/v1"}


class IntegrationsTest(TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.enterContext(patch.dict(environ, {
            "RICHMAN_RESEARCH_DB": str(self.database),
            "RICHMAN_DATA_MODE": "demo",
        }, clear=True))
        self.enterContext(patch.object(logging.getLogger("apprise"), "disabled"))

    def view(self, client):
        result = client.get(PATH).raise_for_status()
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.assertNotIn("private-fixture", result.text)
        return result.json()

    def save(self, client, changes):
        revision = self.view(client)["revision"]
        result = client.put(PATH, json={"revision": revision, "changes": changes})
        self.assertEqual((result.status_code, result.content), (204, b""))

    def test_clearing_explicit_output_limit_restores_unlimited_default(self):
        with TestClient(create_app_from_env()) as client:
            self.assertIsNone(self.view(client)["fields"]["localModelMaxTokens"]["value"])
            self.save(client, {**MODEL, "localModelMaxTokens": "4096"})
            self.assertEqual(client.app.state.research.local_model.max_tokens, 4096)
            self.save(client, {"localModelMaxTokens": None})
            self.assertIsNone(client.app.state.research.local_model.max_tokens)
        with TestClient(create_app_from_env()) as restarted:
            self.assertIsNone(restarted.app.state.research.local_model.max_tokens)
            self.assertEqual(self.view(restarted)["fields"]["localModelMaxTokens"]["source"], "default")

    def test_distinct_reviewer_is_optional_uses_the_same_credential_and_persists_across_restart(self):
        with TestClient(create_app_from_env()) as client:
            self.assertIsNone(self.view(client)["fields"]["localModelReviewer"]["value"])
            self.save(client, {**MODEL, "localModelReviewer": "audit/second"})
            client.put(f"{SETTINGS}/credentials/local_model", json={"key": "private-fixture"}).raise_for_status()
            model = client.app.state.research.local_model
            self.assertEqual((model.name, model.review_name), ("fixture-model", "audit/second"))
            self.assertIsNone(model.max_tokens)
            self.assertEqual(model.api_key, "private-fixture")
            revision = self.view(client)["revision"]
            for bad in ("FIXTURE-MODEL", "invalid\nidentifier", "r" * 121):
                result = client.put(PATH, json={"revision": revision, "changes": {"localModelReviewer": bad}})
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.json()["detail"], "invalid_localModelReviewer")
            self.assertEqual(client.app.state.research.local_model.review_name, "audit/second")
        with TestClient(create_app_from_env()) as client:
            self.assertEqual(client.app.state.research.local_model.review_name, "audit/second")
            self.save(client, {"localModelReviewer": None})
            self.assertIsNone(client.app.state.research.local_model.review_name)
            self.assertIsNone(client.app.state.research.local_model.max_tokens)

    def test_models_are_used_on_new_requests_and_survive_credential_changes_and_restart(self):
        with TestClient(create_app_from_env()) as client:
            engine = client.app.state.research
            self.save(client, {**MODEL, "localModelTimeoutSeconds": "7.5", "localModelMaxTokens": "812",
                               "openaiModel": "cloud-fixture"})
            for provider in ("local_model", "openai"):
                client.put(f"{SETTINGS}/credentials/{provider}", json={"key": "private-fixture"}).raise_for_status()
            self.assertEqual(engine.local_model.api_key, "private-fixture")
            self.assertEqual(str(engine.local_model.url), "http://127.0.0.1:11434/v1/chat/completions")
            self.assertEqual((engine.local_model.timeout, engine.local_model.max_tokens), (7.5, 812))
            self.assertEqual(client.get(SETTINGS).json()["localModel"], MODEL["localModel"])
            with patch("backend.cloud.OpenAIBrief.__call__", autospec=True, side_effect=lambda _, data: demo_brief(data)) as call:
                overview = client.get(f"{AAPL}/overview").raise_for_status().json()
                client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]}).raise_for_status()
                self.assertEqual(call.call_args.args[0]._model, "cloud-fixture")
            self.assertNotIn("OPENAI_MODEL", environ)
        with TestClient(create_app_from_env()) as restarted:
            self.assertEqual(restarted.app.state.research.local_model.name, MODEL["localModel"])
            self.assertEqual(self.view(restarted)["fields"]["openaiModel"]["value"], "cloud-fixture")
            self.save(restarted, {"localModel": None, "localModelUrl": None, "openaiModel": None})
            self.assertIsNone(restarted.app.state.research.local_model)
            self.assertEqual(self.view(restarted)["fields"]["openaiModel"]["value"], "gpt-4.1-mini")

    def test_write_only_channels_do_not_leak_in_responses_or_archive_and_can_be_removed(self):
        channels = {
            "researchNotificationUrls": "jsons://example.org/private-fixture jsons://example.net/private-fixture",
            "briefNotificationUrls": "jsons://notify.example.org/private-fixture",
            "polymarketWebhookUrl": "https://example.org/path?token=private-fixture",
        }
        with TestClient(create_app_from_env()) as client:
            self.save(client, channels)
            self.save(client, {"researchAppUrl": "https://terminal.example.org/reader/"})
            self.assertTrue(client.get(SETTINGS).json()["notify"])
            self.assertEqual(len(client.app.state.research.notification_channels), 2)
            self.assertEqual(client.app.state.research.report_base_url, "https://terminal.example.org/reader")
            self.assertNotIn("private-fixture", client.get(SETTINGS).text)
        self.assertEqual(S_IMODE(Path(f"{self.database}.credentials").stat().st_mode), 0o600)
        self.assertNotIn(b"private-fixture", self.database.read_bytes())
        with TestClient(create_app_from_env()) as client, patch("backend.app.notify_brief") as notify:
            view = self.view(client)
            for key in channels:
                field = view["fields"][key]
                self.assertEqual((field["value"], field["secret"], field["source"]), (None, True, "settings"))
            snapshot = client.get(f"{AAPL}/overview").raise_for_status().json()["snapshotId"]
            client.post(f"{AAPL}/brief", json={"snapshotId": snapshot}).raise_for_status()
            notify.assert_called_once()
            self.save(client, dict.fromkeys(channels))
            client.post(f"{AAPL}/brief", json={"snapshotId": snapshot}).raise_for_status()
            notify.assert_called_once()
            self.assertFalse(client.get(SETTINGS).json()["notify"])
        with TestClient(create_app_from_env()) as client:
            self.assertTrue(all(self.view(client)["fields"][key]["source"] == "default" for key in channels))

    def test_invalid_writes_are_atomic_and_errors_never_echo_the_body(self):
        with TestClient(create_app_from_env()) as client:
            initial = self.view(client)
            for key, value in (
                ("openaiModel", "  "), ("localModelMaxTokens", "1.2"), ("localModelTimeoutSeconds", "inf"),
                ("localModelUrl", "https://not-trusted.example.org/v1"), ("aihotQueries", '["not a map"]'),
                ("aihotEnabled", "yes"), ("researchAppUrl", "///"),
                ("researchAppUrl", "https://richman.test:99999"), ("researchPolymarketCondition", "0x00"),
                ("researchPolymarketAssociations", json.dumps({CONDITION: {
                    "instruments": ["XNAS:UNKNOWN"], "reason": "unknown", "status": "candidate",
                }})), ("researchNotificationUrls", "jsons://example.org/ok invalid://private-fixture"),
                ("briefNotificationUrls", "file:///private-fixture"), ("polymarketWebhookUrl", "ftp://private-fixture"),
                ("researchInstruments", "UNREGISTERED"), ("researchDerivatives", "invalid"),
                ("claudeAcpArgs", '--name "unclosed'), ("equityDirectory", "false"), ("secUserAgent", "User\nAgent"), ("secCiks", "[]"),
                ("researchRss", '[{"name":"news","url":"https://example.org/feed?token=private-fixture","nature":"report"}]'),
            ):
                with self.subTest(field=key):
                    changes = {**MODEL, "aihotQueries": '{"XNAS:MU":"Micron"}', key: value}
                    result = client.put(PATH, json={"revision": initial["revision"], "changes": changes})
                    self.assertEqual((result.status_code, result.json()), (422, {"detail": f"invalid_{key}"}))
            for changes in ({"arbitrary": "private-fixture"}, {"localModelTrustedHosts": "private-fixture"},
                            {"briefNotificationUrls": ["private-fixture"]}, {}, None):
                result = client.put(PATH, json={"revision": initial["revision"], "changes": changes})
                self.assertEqual((result.status_code, result.json()), (422, {"detail": "invalid_integration"}))
            self.assertEqual(self.view(client), initial)
            self.assertIsNone(client.app.state.research.local_model)

    def test_explicit_environment_locks_only_the_corresponding_fields(self):
        environ.update(RICHMAN_PORT="5180", RICHMAN_RESEARCH_APP_URL=" ")
        with TestClient(create_app_from_env()) as client:
            defaults = self.view(client)["fields"]
            self.assertEqual(defaults["researchAppUrl"]["value"], "http://localhost:5180")
            self.assertEqual(defaults["equityDirectory"]["value"], "1")
            self.save(client, {"openaiModel": "saved-model", "equityDirectory": "0"})
        with patch.dict(environ, {"OPENAI_MODEL": "deployed-model",
                                  "RICHMAN_RESEARCH_NOTIFICATION_URLS": "jsons://example.org/private-fixture"}), \
                TestClient(create_app_from_env()) as client:
            view = self.view(client)
            self.assertEqual(view["fields"]["openaiModel"]["value"], "deployed-model")
            for key in ("openaiModel", "researchNotificationUrls"):
                self.assertEqual(view["fields"][key]["source"], "environment")
                result = client.put(PATH, json={"revision": view["revision"], "changes": {key: None}})
                self.assertEqual((result.status_code, result.json()), (409, {"detail": "integration_locked"}))
            self.assertEqual(view["fields"]["researchAuto"]["source"], "default")
            self.assertEqual(view["fields"]["researchAuto"]["value"], "0")
            self.save(client, {"researchAuto": "1"})
            self.save(client, {"equityDirectory": None})
        with TestClient(create_app_from_env()) as client:
            self.assertEqual(self.view(client)["fields"]["openaiModel"]["value"], "saved-model")
            self.assertFalse(client.get(SETTINGS).json()["notify"])

    def test_feature_environment_variables_are_ignored_and_settings_remain_editable(self):
        environ.update(
            RICHMAN_RESEARCH_AUTO="1", RICHMAN_EQUITY_DIRECTORY="0", RICHMAN_RESEARCH_DERIVATIVES="binance",
            RICHMAN_COMPANY_AGENT="1", RICHMAN_RADAR_ENABLED="1",
            RICHMAN_CLAUDE_ENABLED="1", RICHMAN_CLAUDE_PROFILE="local_gateway",
            RICHMAN_CLAUDE_MODEL="env-model", RICHMAN_CLAUDE_ACP_COMMAND="env-acp",
            RICHMAN_CLAUDE_ACP_ARGS="--from-env", RICHMAN_AGENT_ENABLED="1",
        )
        with TestClient(create_app_from_env()) as client:
            fields = self.view(client)["fields"]
            for key, value in (("researchAuto", "0"), ("equityDirectory", "1"), ("researchDerivatives", None),
                               ("companyAgent", "0"), ("radarEnabled", "0"),
                               ("claudeEnabled", "0"), ("claudeProfile", "direct"),
                               ("claudeModel", None), ("claudeAcpCommand", None), ("claudeAcpArgs", None)):
                self.assertEqual(fields[key]["source"], "default")
                self.assertEqual(fields[key]["value"], value)
                self.assertEqual(fields[key]["env"], "")
            self.save(client, {"claudeEnabled": "1", "claudeProfile": "local_gateway", "claudeModel": "saved-model"})
            fields = self.view(client)["fields"]
            self.assertEqual(fields["claudeEnabled"]["value"], "1")
            self.assertEqual(fields["claudeProfile"]["value"], "local_gateway")
            self.assertEqual(fields["claudeModel"]["value"], "saved-model")
            config = client.app.state.research.integrations.values
            self.assertEqual(config.get("RICHMAN_CLAUDE_MODEL"), "saved-model")
            self.assertEqual(config.get("RICHMAN_CLAUDE_PROFILE"), "local_gateway")
            self.assertIsNone(client.app.state.research.acp_agent_model)
            self.assertFalse(agent_enabled(ClaudeConfig.from_settings(config)))

    def test_two_writers_storage_failure_and_read_only_archive(self):
        with TestClient(create_app_from_env()) as first, TestClient(create_app_from_env()) as second:
            old = self.view(first)
            self.save(first, {"openaiModel": "saved-model"})
            for client in (first, second):
                result = client.put(PATH, json={"revision": old["revision"], "changes": MODEL})
                self.assertEqual((result.status_code, result.json()), (409, {"detail": "integrations_changed"}))
                self.assertEqual(self.view(client)["fields"]["openaiModel"]["value"], "saved-model")
            with patch.object(first.app.state.credentials, "save_integrations", side_effect=sqlite3.OperationalError):
                result = first.put(PATH, json={"revision": self.view(first)["revision"], "changes": MODEL})
                self.assertEqual((result.status_code, result.json()), (503, {"detail": "integration_storage_unavailable"}))
                self.assertIsNone(first.app.state.research.local_model)
            first.get(SETTINGS).raise_for_status()
        with TestClient(create_app(research_store=ResearchStore(self.database, read_only=True))) as offline:
            result = offline.put(PATH, json={"revision": self.view(offline)["revision"], "changes": MODEL})
            self.assertEqual((result.status_code, result.json()), (409, {"detail": "integration_locked"}))

    def test_research_inputs_change_together_and_do_not_replace_manual_watches(self):
        with TestClient(create_app_from_env()) as client:
            engine = client.app.state.research
            engine.store.follow_instrument("XNAS:AMD")
            associations = {CONDITION: {"instruments": ["XNAS:MU"], "reason": "fixture", "status": "confirmed"}}
            self.save(client, {"researchInstruments": "XNAS:MU", "researchPolymarketCondition": CONDITION,
                               "researchPolymarketAssociations": json.dumps(associations), "researchDerivatives": "binance"})
            settings = client.get(SETTINGS).raise_for_status().json()
            self.assertEqual(settings["instruments"], ["XNAS:MU", "XNAS:AMD"])
            self.assertEqual(engine.plan("跟踪概率").conditionId, CONDITION)
            self.assertEqual(engine.polymarket_associations[CONDITION].instruments, ["XNAS:MU"])
            self.assertTrue(engine.use_derivatives)
            self.save(client, {"researchPolymarketCondition": None, "researchPolymarketAssociations": None,
                               "researchDerivatives": None, "researchInstruments": None})
            self.assertIsNone(engine.condition)
            self.assertFalse(engine.use_derivatives)
            self.assertEqual(engine.polymarket_associations, {})
            self.assertEqual(client.get(SETTINGS).json()["instruments"], [*engine.default_assets, "XNAS:AMD"])

    def test_aihot_requires_settings_and_live_radar(self):
        environ.update(RICHMAN_AIHOT_URL="http://127.0.0.1:3000", RICHMAN_NEWS_VENDORS="aihot",
                       RICHMAN_AIHOT_ENABLED="1", RICHMAN_AIHOT_QUERIES='{"XNAS:AAPL":"private-fixture"}')
        with TestClient(create_app_from_env()) as client:
            view = self.view(client)
            self.assertNotIn("aihotUrl", view["fields"])
            for key in ("aihotEnabled", "aihotQueries"):
                self.assertEqual(view["fields"][key]["env"], "")
                self.assertEqual(view["fields"][key]["source"], "default")
            self.assertEqual(view["fields"]["aihotEnabled"]["value"], "0")
            self.assertEqual(client.put(PATH, json={"revision": view["revision"],
                             "changes": {"aihotUrl": "https://example.org"}}).status_code, 422)
            self.save(client, {"aihotQueries": '{"XNAS:AAPL":"Apple"}', "aihotEnabled": "1", "radarEnabled": "1"})
            self.assertNotIn("AIHOT", client.get(SETTINGS).json()["configured"])
            self.assertFalse(client.get("/api/v1/research/radar").json()["aihotEnabled"])
        environ.update(RICHMAN_DATA_MODE="live", RICHMAN_AIHOT_ENABLED="0")
        with patch("backend.research_radar.run_radar"), TestClient(create_app_from_env()) as client:
            def check(enabled):
                dashboard = client.get("/api/v1/research/radar").raise_for_status().json()
                self.assertEqual(dashboard["aihotEnabled"], enabled)
                feeds = [s for s in dashboard["feeds"] if s["group"] == "aihot"]
                self.assertEqual(len(feeds), 5)
                self.assertTrue(all((s["state"] != "disabled") == enabled for s in feeds))
                self.assertEqual("AIHOT" in client.get(SETTINGS).json()["configured"], enabled)

            check(True)
            self.save(client, {"aihotEnabled": "0"})
            check(False)
            self.save(client, {"aihotEnabled": "1", "radarEnabled": "0"})
            check(False)

    def test_live_switches_start_once_disable_and_survive_restart(self):
        environ.update(RICHMAN_DATA_MODE="live")

        async def idle(*args):
            await asyncio.Future()

        jobs = [self.enterContext(patch("backend." + job, side_effect=idle)) for job in (
            "research.ResearchEngine._loop", "research.ResearchEngine._earnings_loop",
            "research.ResearchEngine._cpi_loop", "company_agent.run", "research_radar.run_radar",
        )]
        on = {"researchAuto": "1", "companyAgent": "1", "radarEnabled": "1"}
        off = dict.fromkeys(on, "0")
        with TestClient(create_app_from_env()) as client:
            engine = client.app.state.research
            self.assertFalse(engine.automatic)
            for job in jobs:
                job.assert_not_awaited()
            self.save(client, on)
            self.assertTrue(client.get(SETTINGS).json()["automatic"])
            self.assertTrue(engine.radar_enabled)
            for job in jobs:
                job.assert_awaited_once()
            self.save(client, off)
            self.assertFalse(engine.automatic)
            self.assertFalse(engine.radar_enabled)
            self.save(client, on)
            self.save(client, {"openaiModel": "saved-model"})
            for job in jobs:
                job.assert_awaited_once()
        with TestClient(create_app_from_env()) as client:
            self.assertTrue(client.app.state.research.automatic)
            for job in jobs:
                self.assertEqual(job.await_count, 2)
            self.save(client, off)
        with TestClient(create_app_from_env()) as client:
            self.assertFalse(client.app.state.research.automatic)
            for job in jobs:
                self.assertEqual(job.await_count, 2)

    def test_directory_switch_controls_search_and_add_without_restart(self):
        environ.update(RICHMAN_DATA_MODE="live")
        path = "/api/v1/instruments/directory"
        with patch("backend.app.EquityDirectory.find", return_value={"source": "nasdaq_trader", "asOf": None,
                   "matches": []}) as lookup, TestClient(create_app_from_env()) as client:
            def search():
                return client.get(path, params={"q": "TEST"}).raise_for_status().json()["source"]

            self.save(client, {"equityDirectory": "0"})
            self.assertEqual(search(), "none")
            result = client.post(path, json={"instrumentId": "XNAS:TEST", "name": "Testing"})
            self.assertEqual((result.status_code, result.json()["detail"]), (409, "instrument_directory_disabled"))
            lookup.assert_not_called()
            self.save(client, {"equityDirectory": None})
            self.assertEqual(search(), "nasdaq_trader")
            lookup.assert_called_once_with("TEST")
            self.save(client, {"equityDirectory": "0"})
        with TestClient(create_app_from_env()) as client:
            self.assertEqual(search(), "none")

    def test_task_model_uses_current_adapter_settings_without_launching_a_process(self):
        environ.update(RICHMAN_DATA_MODE="live")
        with TestClient(create_app_from_env()) as client:
            current = client.app.state.agent_tasks.model_getter
            self.assertIsNone(current())
            self.save(client, {"claudeEnabled": "1", "claudeProfile": "local_gateway", "claudeModel": "saved-model",
                               "claudeAcpCommand": "test-adapter", "claudeAcpArgs": '--name "two words"'})
            first = current()
            self.assertEqual((first.name, first.executable, first.args), ("saved-model", "test-adapter", ("--name", "two words")))
            self.save(client, {"claudeAcpCommand": "new-adapter"})
            self.assertEqual(current().executable, "new-adapter")
            self.assertEqual(first.executable, "test-adapter")
            self.save(client, MODEL)
            self.assertEqual(current().name, MODEL["localModel"])
            self.save(client, {"localModel": None, "localModelUrl": None, "claudeProfile": "direct"})
            self.assertIsNone(current())
            self.save(client, {"claudeProfile": "local_gateway", "claudeEnabled": "0"})
            self.assertIsNone(current())
