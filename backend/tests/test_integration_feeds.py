import json
from datetime import UTC, datetime
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app_from_env
from backend.polymarket_alerts import AlertHistory, OpportunityMonitor
from backend.polymarket_source import PublicPolymarket
from backend.research_sources import validate_source_setting


SETTINGS = "/api/v1/research/settings"
INTEGRATIONS = f"{SETTINGS}/integrations"
WEBHOOK = "https://notifications.example.test/private-fixture?token=private-fixture"
FEED = {"name": "News", "nature": "report", "url": "https://news.example.org/releases?format=rss"}


class IntegrationFeedsTest(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_AUTO": "0",
            "RICHMAN_RESEARCH_DB": str(folder / "research.sqlite3"),
            "RICHMAN_POLYMARKET_ALERTS_DB": str(folder / "alerts.sqlite3"),
        }, clear=True))

    @staticmethod
    def save_settings(client, changes):
        revision = client.get(INTEGRATIONS).raise_for_status().json()["revision"]
        client.put(INTEGRATIONS, json={"changes": changes, "revision": revision}).raise_for_status()

    def test_macro_and_filings_keep_the_full_order_while_credentials_change(self):
        with TestClient(create_app_from_env()) as client:
            engine = client.app.state.research
            routes = client.get(SETTINGS).raise_for_status().json()["feedRoutes"]
            self.assertEqual((routes["macro"], routes["filings"]), (["fred"], ["sec_edgar"]))
            for name, fallback in (("macro", "fred"), ("filings", "sec_edgar")):
                path = f"{SETTINGS}/feeds/{name}"
                order = ["gdelt_cloud", fallback]
                client.put(path, json={"vendors": order, "previous": None}).raise_for_status()
                self.assertEqual(client.get(SETTINGS).json()["feedRoutes"][name], order)
            self.assertEqual((engine.sources.macro_vendors, engine.sources.filing_vendors), (("fred",), ()))
            self.save_settings(client, {
                "secUserAgent": "Richman fixture contact@example.org",
                "secCiks": '{"XNAS:MU":"723125"}', "researchRss": json.dumps([FEED]),
            })
            self.assertEqual(engine.sources.filing_vendors, ("sec_edgar",))
            credentials = f"{SETTINGS}/credentials/gdelt_cloud"
            client.put(credentials, json={"key": "gdelt-fixture"}).raise_for_status()
            self.assertEqual(engine.sources.macro_vendors, ("gdelt_cloud", "fred"))
            self.assertEqual(engine.sources.filing_vendors, ("gdelt_cloud", "sec_edgar"))
            self.assertEqual(engine.sources._companies, {"0000723125": ["XNAS:MU"]})
            self.assertEqual(str(engine.sources._feeds[0][1].url), FEED["url"])
            self.assertIn("RSS / Atom", client.get(SETTINGS).json()["configured"])
            self.save_settings(client, {"researchRss": "[]"})
            self.assertNotIn("RSS / Atom", client.get(SETTINGS).json()["configured"])
            client.delete(credentials).raise_for_status()
            self.assertEqual((engine.sources.macro_vendors, engine.sources.filing_vendors), (("fred",), ("sec_edgar",)))
        with TestClient(create_app_from_env()) as restarted:
            routes = restarted.get(SETTINGS).json()["feedRoutes"]
            self.assertEqual(routes["filings"], ["gdelt_cloud", "sec_edgar"])
            restarted.put(f"{SETTINGS}/feeds/filings", json={"vendors": None, "previous": routes["filings"]}).raise_for_status()
            self.assertEqual(restarted.get(SETTINGS).json()["feedRoutes"]["filings"], ["sec_edgar"])

    def test_explicit_vendor_variables_lock_each_corresponding_order(self):
        environ.update(RICHMAN_MACRO_VENDORS="gdelt_cloud", RICHMAN_FILINGS_VENDORS="gdelt_cloud",
                       RICHMAN_PREDICTION_VENDORS="skewtape")
        with TestClient(create_app_from_env()) as client:
            settings = client.get(SETTINGS).json()
            for name, locked in (("macro", "gdelt_cloud"), ("filings", "gdelt_cloud"), ("prediction", "skewtape")):
                self.assertNotIn(name, settings["feedChoices"])
                self.assertEqual(settings["feedRoutes"][name], [locked])
                response = client.put(f"{SETTINGS}/feeds/{name}", json={"vendors": None, "previous": None})
                self.assertEqual((response.status_code, response.json()), (409, {"detail": "feed_order_locked"}))

    def test_prediction_lifespan_uses_saved_order_and_only_starts_webhook_with_official_source(self):
        with patch("backend.polymarket_alerts.OpportunityMonitor", autospec=True) as monitor:
            with TestClient(create_app_from_env()) as first:
                self.assertIsInstance(first.app.state.prediction_markets.source, PublicPolymarket)
                self.save_settings(first, {"polymarketWebhookUrl": WEBHOOK})
                first.put(f"{SETTINGS}/feeds/prediction", json={"vendors": ["skewtape"], "previous": None}).raise_for_status()
                self.assertIsInstance(first.app.state.prediction_markets.source, PublicPolymarket)
                pending = first.get(SETTINGS).raise_for_status().json()
                self.assertEqual(pending["feedRoutes"]["prediction"], ["skewtape"])
                self.assertIn("Polymarket", pending["configured"])
            with TestClient(create_app_from_env()) as second:
                self.assertNotIsInstance(second.app.state.prediction_markets.source, PublicPolymarket)
                self.assertNotIn("Polymarket", second.get(SETTINGS).raise_for_status().json()["configured"])
                second.put(f"{SETTINGS}/feeds/prediction", json={"vendors": None, "previous": ["skewtape"]}).raise_for_status()
            monitor.assert_not_called()
            with TestClient(create_app_from_env()) as third:
                self.assertIsInstance(third.app.state.prediction_markets.source, PublicPolymarket)
                monitor.assert_called_once()
                self.assertEqual(monitor.call_args.args[3], httpx.URL(WEBHOOK))

    def test_source_edits_reject_partial_mappings_and_private_links(self):
        validate_source_setting("RICHMAN_RESEARCH_RSS", json.dumps([FEED]))
        with self.assertRaises(ValueError):
            validate_source_setting("RICHMAN_SEC_USER_AGENT", "Richman\nInvalid")
        with self.assertRaises(ValueError):
            validate_source_setting("RICHMAN_SEC_CIKS", '{"XNAS:MU":723125,"bad":"not-a-CIK"}')
        with self.assertRaises(ValueError):
            validate_source_setting("RICHMAN_RESEARCH_RSS", json.dumps([FEED] * 7))
        for url in (
            "http://localhost/feed", "http://10.0.0.1/feed", "https://user:secret@news.example.org/feed",
            "https://news.example.org/feed?API-Key=secret", "https://news.example.org/feed#access_token=secret",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_source_setting("RICHMAN_RESEARCH_RSS", json.dumps([FEED, {**FEED, "url": url}]))


class WebhookPrivacyTest(IsolatedAsyncioTestCase):
    async def test_webhook_secret_is_excluded_from_httpx_logs(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "alerts.sqlite3"
        transport = httpx.MockTransport(lambda _: httpx.Response(204))
        async with httpx.AsyncClient(transport=transport) as client:
            monitor = OpportunityMonitor(None, AlertHistory(path), client, httpx.URL(WEBHOOK))
            with self.assertLogs("httpx", level="INFO") as logs:
                await monitor._notify(SimpleNamespace(id="1", title="Test", slug="fixture"), datetime.now(UTC), {})
                await client.get("https://public.example.org/normal")
            self.assertNotIn("private-fixture", str(logs.output))
            self.assertIn("public.example.org", str(logs.output))
