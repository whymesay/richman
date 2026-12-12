import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.models import SourceMeta
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, Book, DemoPolymarket, UpstreamUnavailable
from backend.research_sources import SourceBatch
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
NOW = datetime(2026, 12, 2, 16, tzinfo=UTC)


class QualityTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "quality.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_INSTRUMENTS": "XNAS:MU",
        }, clear=True))
        app = create_app(research_store=ResearchStore(self.path))
        self.engine = app.state.research
        self.engine.now = lambda: NOW
        self.client = self.enterContext(TestClient(app))

    def view(self, days=7):
        return self.client.get(f"{ROOT}/quality", params={"days": days}).raise_for_status().json()

    def report(self):
        return self.client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()

    def test_measures_snapshot_and_prediction_without_counting_news_duration_twice(self):
        self.assertEqual(self.view()["providers"], [])
        with patch("backend.research.perf_counter", side_effect=[1, 1.120, 2, 2.050]):
            report = self.report()
        view = self.view()
        self.assertEqual((view["reportCount"], view["legacyCount"]), (1, 0))
        row, = view["providers"]
        fresh = sum(meta["status"] == "fresh" for meta in report["sources"])
        self.assertEqual((row["source"], row["mode"], row["fresh"], row["successRate"]), ("demo", "demo", fresh, fresh / 3))
        self.assertEqual((row["timedCount"], row["meanMs"], row["p95Ms"]), (2, 85, 120))
        self.assertEqual({item["scope"]: item["elapsedMs"] for item in row["recent"]},
                         {"snapshot": 50, "prediction": 120, "news": None})
        self.assertEqual({item["reportId"] for item in row["recent"]}, {report["id"]})
        self.assertIsNone(row["lastFailure"])

    def test_failed_instrument_is_never_assigned_to_a_vendor_or_exposes_exception_text(self):
        self.engine.overview = Mock(side_effect=TimeoutError("https://vendor.invalid?key=REDACTED_SECRET"))
        self.report()
        view = self.view()
        self.assertNotIn("REDACTED_SECRET", json.dumps(view))
        row = next(row for row in view["providers"] if row["mode"] == "unknown")
        self.assertEqual((row["total"], row["unavailable"], row["successRate"]), (1, 1, 0))
        self.assertEqual((row["lastFailure"]["reason"], row["lastFailure"]["target"]), ("timeout", "XNAS:MU"))
        self.assertEqual(row["timedCount"], 1)
        self.assertIsNotNone(row["meanMs"])

    def test_archived_status_is_preserved_across_rolling_window_and_legacy_records_have_no_timer(self):
        self.engine.sources = Mock()
        self.engine.sources.collect.return_value = SourceBatch(statuses=[
            SourceMeta(source="fred:CPIAUCSL", status="fresh", fetchedAt=NOW, through=None),
            SourceMeta(source="fred:DGS2", status="empty", fetchedAt=NOW, through=None),
            SourceMeta(source="fred:UNRATE", status="stale", fetchedAt=NOW, through=NOW - timedelta(days=45)),
            SourceMeta(source="fred:config", status="unavailable", fetchedAt=None, through=None),
            SourceMeta(source="none", status="empty", fetchedAt=None, through=None),
            SourceMeta(source="https://example.invalid/?key=REDACTED_SECRET", status="unavailable", fetchedAt=None, through=None),
        ])
        self.report()
        view = self.view()
        self.assertEqual(view["excludedCount"], 1)
        self.assertNotIn("REDACTED_SECRET", json.dumps(view))
        row = next(row for row in view["providers"] if row["mode"] == "live")
        self.assertEqual((row["source"], row["fresh"], row["empty"], row["stale"], row["unavailable"]), ("fred", 1, 1, 1, 1))
        self.assertEqual(row["successRate"], .25)
        self.assertEqual((row["timedCount"], row["meanMs"], row["p95Ms"]), (0, None, None))
        self.assertEqual(row["lastFailure"]["reason"], "configuration")
        with self.engine.store.connect() as db:
            db.execute("DROP TABLE research_quality")
        self.engine.now = lambda: NOW + timedelta(days=8)
        self.assertEqual(self.view()["reportCount"], 0)
        archived = self.view(30)
        self.assertEqual((archived["legacyCount"], archived["reportCount"]), (1, 1))
        self.assertTrue(all(row["timedCount"] == 0 for row in archived["providers"]))
        self.assertNotIn("REDACTED_SECRET", json.dumps(archived))
        unassigned = next(row for row in archived["providers"] if row["mode"] == "unknown")
        self.assertEqual(unassigned["lastFailure"]["reason"], "unknown")
        self.assertEqual(unassigned["lastFailure"]["scope"], "archive")

    def test_window_filters_and_recent_details_do_not_truncate_summary(self):
        for index in range(4):
            self.engine.now = lambda: NOW + timedelta(hours=index)
            self.report()
        row = self.view(1)["providers"][0]
        self.assertEqual((row["total"], len(row["recent"])), (12, 8))
        self.assertEqual(row["recent"][0]["createdAt"], "2026-12-02T19:00:00Z")
        for days in (0, 91):
            self.assertEqual(self.client.get(f"{ROOT}/quality", params={"days": days}).status_code, 422)

    def test_secondary_prediction_attempts_include_deduplicated_failures_empty_results_and_recovery(self):
        self.engine.now = lambda: datetime(2026, 12, 1, 14, tzinfo=UTC)
        class TightBook(DemoPolymarket):
            async def book(self, condition_id, asset_id):
                return Book(Decimal("0.46"), Decimal("0.54"))

        markets = PredictionMarkets(TightBook(), now=self.engine.now)
        self.client.app.state.prediction_markets = markets
        for outcome in ("Yes", "No", "No"):
            self.client.post(f"{ROOT}/alerts", json={
                "name": f"跟踪 {outcome}", "kind": "probability", "conditionId": DEMO_OPEN,
                "outcome": outcome, "comparison": "gte", "threshold": .4,
            }).raise_for_status()
        read = markets.probability_detail
        for scenario, expected, reason in [
            (UpstreamUnavailable, "unavailable", "upstream_unavailable"),
            (TimeoutError, "unavailable", "timeout"),
            (None, "empty", None),
            ("recovered", "fresh", None),
        ]:
            calls = []

            async def observe(condition, outcome):
                calls.append(outcome)
                if outcome == "Yes" or scenario == "recovered":
                    return await read(condition, outcome)
                if scenario is None:
                    return None
                raise scenario("REDACTED_SECRET")

            with patch.object(markets, "probability_detail", observe), patch(
                "backend.research_alerts.perf_counter", side_effect=[1, 1.05],
            ):
                report = self.report()
            self.assertEqual(calls, ["Yes", "No"])
            row, = self.view()["providers"]
            samples = [item for item in row["recent"] if item["reportId"] == report["id"] and item["scope"] == "prediction"]
            self.assertEqual(len(samples), 2)
            self.assertEqual(samples[0]["status"], "fresh")
            self.assertEqual((samples[1]["status"], samples[1]["reason"], samples[1]["elapsedMs"], samples[1]["target"]),
                             (expected, reason, 50, "No"))
            self.assertNotIn("REDACTED_SECRET", json.dumps(row))
            if reason:
                self.assertEqual(row["lastFailure"]["reason"], reason)
            rules = self.client.get(f"{ROOT}/alerts").raise_for_status().json()["rules"]
            self.assertEqual({rule["lastStatus"] for rule in rules if rule["outcome"] == "No"},
                             {"unavailable"} if scenario != "recovered" else {"matched"})
        self.assertEqual((row["total"], row["timedCount"], row["unavailable"], row["empty"]), (16, 12, 2, 1))
