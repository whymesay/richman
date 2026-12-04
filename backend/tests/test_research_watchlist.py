import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
FOLLOW = f"{ROOT}/settings/watchlist"
WATCH_ENV = "RICHMAN_RESEARCH_INSTRUMENTS"
QQQ, IBM, AMD, MRVL = "XNAS:QQQ", "XNYS:IBM", "XNAS:AMD", "XNAS:MRVL"
UNREGISTERED = "XNAS:UNREGISTERED"
NOW = datetime(2026, 12, 3, 22, tzinfo=UTC)


class ResearchWatchlistTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_POLYMARKET_MODE": "demo"}, clear=True))
        self.database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.provider = DemoUsEquityProvider()

    def client(self, configured):
        with patch.dict("os.environ", {WATCH_ENV: configured}):
            app = create_app(self.provider, research_store=ResearchStore(self.database))
        app.state.research.now = lambda: NOW
        return TestClient(app)

    def settings(self, client):
        return client.get(f"{ROOT}/settings").raise_for_status().json()

    def run_close(self, client):
        return client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()

    def test_preexisting_watch_configuration_and_amd_addition_survive_reopening_the_database(self):
        legacy = Path(__file__).with_name("research_before_event_analysis.sql")
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript(legacy.read_text(encoding="utf-8"))
        previous_id = "00000000000040008000000000000019"
        configured = f"{QQQ}, {IBM}, {UNREGISTERED}"
        with self.client(configured) as client:
            previous = client.get(f"{ROOT}/history/{previous_id}").raise_for_status().json()
            settings = self.settings(client)
            self.assertEqual((settings["instruments"], settings["unknownInstruments"]), ([QQQ, IBM], [UNREGISTERED]))
            catalogue = {item["id"]: item for item in client.get("/api/v1/instruments").raise_for_status().json()}
            for instrument in (AMD, MRVL, "XNAS:ARM", "XNAS:ALAB"):
                self.assertEqual((catalogue[instrument]["mic"], catalogue[instrument]["currency"]), ("XNAS", "USD"))

            old_watch = self.run_close(client)
            self.assertEqual([mark["id"] for mark in old_watch["marks"] if mark["category"] == "equity"], [QQQ, IBM])
            for _ in range(2):
                checked = client.post(FOLLOW, json={"instrumentId": AMD}).raise_for_status().json()
                self.assertEqual((checked["source"], checked["status"]), ("demo", "fresh"))
            self.assertEqual(self.settings(client)["instruments"], [QQQ, IBM, AMD])
            current = self.run_close(client)
            self.assert_amd_evidence(client, current)

        with self.client(configured) as restarted:
            self.assertEqual(self.settings(restarted)["instruments"], [QQQ, IBM, AMD])
            self.assertEqual(restarted.get(f"{ROOT}/history/{previous_id}").raise_for_status().json(), previous)
            report = self.run_close(restarted)
            self.assertEqual([mark["id"] for mark in report["marks"] if mark["category"] == "equity"], [QQQ, IBM, AMD])
            self.assert_amd_evidence(restarted, report)

    def assert_amd_evidence(self, client, report):
        mark = next(mark for mark in report["marks"] if mark["id"] == AMD)
        raw = client.get(f"/api/v1/instruments/{AMD}/overview").raise_for_status().json()
        evidence = client.get(f"{ROOT}/evidence/{mark['evidenceId']}", params={"reportId": report["id"]}).raise_for_status().json()
        self.assertEqual((mark["source"], evidence["instruments"], evidence["value"]), ("demo", [AMD], raw["bars"][-1]["close"]))

    def test_unknown_instrument_and_unavailable_source_have_distinct_errors(self):
        with self.client(UNREGISTERED) as client:
            settings = self.settings(client)
            self.assertEqual((settings["instruments"], settings["unknownInstruments"]), ([], [UNREGISTERED]))
            with patch.object(self.provider, "snapshot", side_effect=AssertionError("Unknown instrument reached the data source")):
                unknown = client.post(FOLLOW, json={"instrumentId": UNREGISTERED})
                self.assertEqual((unknown.status_code, unknown.json()), (404, {"detail": "instrument_not_found"}))
                self.assertFalse(any(mark["category"] == "equity" for mark in self.run_close(client)["marks"]))

            data = self.provider.snapshot(MRVL)
            for status in ("unavailable", "empty", "stale"):
                with self.subTest(status=status):
                    outage = replace(data, market_meta=data.market_meta.model_copy(update={"status": status}))
                    with patch.object(self.provider, "snapshot", return_value=outage):
                        unavailable = client.post(FOLLOW, json={"instrumentId": MRVL})
                    self.assertEqual((unavailable.status_code, unavailable.json()), (503, {"detail": "market_source_unavailable"}))
                    self.assertEqual(self.settings(client)["instruments"], [])
            client.post(FOLLOW, json={"instrumentId": MRVL}).raise_for_status()
            self.assertEqual(self.settings(client)["instruments"], [MRVL])
