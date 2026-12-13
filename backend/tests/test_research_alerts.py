import asyncio
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, DEMO_SETTLED, DemoPolymarket
from backend.research_earnings_archive import EarningsCalendar, EarningsCalendarRow, EarningsSourceCheck
from backend.research_sources import MacroPoint, SourceBatch, _series
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
ALERTS = f"{ROOT}/alerts"
AAPL, MU = "XNAS:AAPL", "XNAS:MU"


class AlertLifecycleTest(IsolatedAsyncioTestCase):
    async def test_shutdown_joins_an_in_progress_earnings_check(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_POLYMARKET_MODE": "demo"}, clear=True))
        engine = create_app().state.research
        started, release, finished = asyncio.Event(), Event(), Event()
        loop = asyncio.get_running_loop()

        def check():
            loop.call_soon_threadsafe(started.set)
            if release.wait(3):
                finished.set()

        with patch.object(engine, "refresh_earnings_calendar", side_effect=check):
            task = asyncio.create_task(engine._earnings_loop())
            try:
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
            finally:
                release.set()
                if not task.cancelling():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(task.cancelled())
            self.assertTrue(finished.is_set())


class AlertTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_INSTRUMENTS": AAPL,
        }, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3"
        self.now = datetime(2026, 12, 1, 14, tzinfo=UTC)
        self.provider = DemoUsEquityProvider()

    def client(self):
        app = self.app = create_app(self.provider, research_store=ResearchStore(self.path))
        self.engine = app.state.research
        self.engine.now = lambda: self.now
        markets = PredictionMarkets(DemoPolymarket(), now=self.engine.now, elapsed=lambda: self.now.timestamp())
        client = self.enterContext(TestClient(app))
        app.state.prediction_markets = markets
        return client

    def add(self, client, kind, **fields):
        response = client.post(ALERTS, json={"name": kind, "kind": kind, **fields})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def run_report(self, client):
        response = client.post(f"{ROOT}/run", json={"period": "intraday"})
        self.assertEqual(response.status_code, 201)
        return response.json()

    def state(self, client):
        return client.get(ALERTS).raise_for_status().json()

    def test_all_five_kinds_use_archived_evidence_and_survive_restart(self):
        client = self.client()
        self.add(client, "price", instrumentId=MU, comparison="gte", threshold=1)
        self.add(client, "volume", instrumentId=MU, comparison="lte", threshold=10)
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=0.47)
        self.add(client, "macro", seriesId="DGS10", comparison="gte", threshold=3)
        self.add(client, "earnings", instrumentId=AAPL, daysBefore=9)
        yesterday = self.now.date() - timedelta(days=1)
        batch = SourceBatch(macro=[_series("DGS10", [MacroPoint(date=yesterday, value=3.1, vintageDate=yesterday)])])
        self.engine.sources = Mock(collect=Mock(return_value=batch))
        first = self.run_report(client)
        self.assertIn(MU, {mark["id"] for mark in first["marks"]})
        self.run_report(client)
        hits = self.state(client)["history"]
        self.assertCountEqual([hit["kind"] for hit in hits], ["price", "volume", "earnings", "macro", "probability"])
        for hit in hits:
            if hit["kind"] == "earnings":
                self.assertEqual(hit["earningsDate"], "2026-12-10")
                self.assertIsNone(hit["reportId"])
            else:
                self.assertEqual(hit["reportId"], first["id"])
                self.assertIn(hit["evidenceId"], {item["id"] for item in first["evidence"]})
        self.assertEqual({item["source"] for item in hits}, {"demo", "fred:DGS10"})
        self.assertTrue(all(not row.deliveries for row in self.engine.store.runs()))
        reopened = self.client()
        self.assertEqual(self.state(reopened)["history"], hits)

    def test_stale_and_paused_observations_cannot_fire_or_rearm(self):
        client = self.client()
        rule = self.add(client, "price", instrumentId=AAPL, comparison="gte", threshold=100)
        url = f"{ALERTS}/{rule['id']}"
        snapshot = self.engine.overview(AAPL)
        def observe(value, status):
            self.now += timedelta(minutes=1)
            bar = snapshot.bars[-1].model_copy(update={"close": value})
            self.engine.overview = Mock(return_value=snapshot.model_copy(update={
                "marketMeta": snapshot.marketMeta.model_copy(update={"status": status}), "bars": [*snapshot.bars[:-1], bar],
            }))
            self.run_report(client)

        observe(120, "stale")
        self.assertEqual(self.state(client)["rules"][0]["lastStatus"], "stale")
        self.assertEqual(self.state(client)["history"], [])
        observe(120, "fresh")
        observe(90, "stale")
        observe(130, "fresh")
        self.assertEqual(len(self.state(client)["history"]), 1)
        client.patch(url, json={"enabled": False}).raise_for_status()
        observe(90, "fresh")
        client.patch(url, json={"enabled": True}).raise_for_status()
        observe(120, "fresh")
        self.assertEqual(len(self.state(client)["history"]), 1)
        observe(90, "fresh")
        observe(120, "fresh")
        self.assertEqual(len(self.state(client)["history"]), 2)
        client.delete(url).raise_for_status()
        self.assertEqual(self.state(client)["rules"], [])
        self.assertEqual(len(self.state(client)["history"]), 2)
        self.assertEqual(client.patch(url, json={"enabled": True}).json()["detail"], "alert_not_found")

    def test_report_quote_cannot_trigger_at_or_after_market_deadline(self):
        self.now = datetime(2026, 12, 1, 21, 55, tzinfo=UTC)
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)
        for minute in (0, 2):
            self.now = datetime(2026, 12, 1, 22, minute, tzinfo=UTC)
            report = self.run_report(client)
            quote = next(item for item in report["evidence"] if item["kind"] == "probability")
            self.assertEqual(quote["polymarket"]["marketEndUtc"], "2026-12-01T22:00:00Z")
            state = self.state(client)
            self.assertEqual(state["history"], [])
            self.assertEqual(state["rules"][0]["lastStatus"], "unavailable")

    def test_deadline_rechecked_after_report_collection(self):
        self.now = datetime(2026, 12, 1, 21, 59, 50, tzinfo=UTC)
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)

        def collect(_):
            self.now += timedelta(seconds=10)
            return SourceBatch()

        self.engine.sources = Mock(collect=collect)
        self.run_report(client)
        self.assertEqual(self.state(client)["history"], [])

    def test_deadline_rechecked_after_evaluating_predictions(self):
        self.now = datetime(2026, 12, 1, 21, 59, 50, tzinfo=UTC)
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)

        def evaluate(*_):
            self.now += timedelta(seconds=11)
            return []

        with patch.object(self.engine, "_evaluate", side_effect=evaluate):
            report = self.run_report(client)
        self.assertEqual(report["createdAt"], "2026-12-01T21:59:50Z")
        self.assertEqual(self.state(client)["history"], [])

    def test_earnings_check_failure_cannot_fail_an_already_committed_report(self):
        client = self.client()
        self.add(client, "earnings", instrumentId=AAPL, daysBefore=10)
        with patch.object(self.engine.earnings, "calendar", side_effect=sqlite3.OperationalError("synthetic lock")):
            with self.assertLogs("uvicorn.error.richman.research", level="WARNING") as log:
                report = self.run_report(client)
        self.assertIn(report["id"], log.output[0])
        self.assertNotIn("synthetic lock", str(log.output))
        run, = self.engine.store.runs()
        self.assertEqual((run.id, run.status), (report["id"], "completed"))
        self.assertEqual(self.engine.store.report(run.id).model_dump(mode="json"), report)
        self.assertEqual(self.state(client)["history"], [])
        client.post(f"{ROOT}/earnings/refresh").raise_for_status()
        self.assertEqual(len(self.state(client)["history"]), 1)

    def test_closed_market_is_not_replaced_with_a_last_trade_or_a_different_outcome(self):
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="No", comparison="gte", threshold=.4)

        class Closed(DemoPolymarket):
            async def markets(self, condition_id=None):
                return [dict(item, closed=True) for item in await super().markets(condition_id)]

        self.app.state.prediction_markets = PredictionMarkets(Closed(), now=self.engine.now)
        self.run_report(client)
        self.assertEqual(self.state(client)["history"], [])
        self.engine.condition = DEMO_SETTLED
        self.app.state.prediction_markets = PredictionMarkets(DemoPolymarket(), now=self.engine.now)
        report = self.run_report(client)
        hit, = self.state(client)["history"]
        self.assertIn("Yes", hit["conditionLabel"])
        self.assertIn(hit["evidenceId"], {row["id"] for row in report["evidence"]})

    def test_refresh_checks_confirmed_upcoming_earnings_only(self):
        client = self.client()
        self.add(client, "earnings", instrumentId=MU, daysBefore=1)
        self.assertIn(MU, {item.id for item in self.engine._earnings_instruments()})
        row = EarningsCalendarRow(id="example", instrumentId=MU, symbol="MU", date=date(2026, 12, 2),
                                  source="issuer", confirmed=True, actualAvailableAt=None, estimate=None, estimateHistory=[])
        check = EarningsSourceCheck(source="issuer", status="ok", checkedAt=self.now)
        def refresh(item, source=check):
            calendar = EarningsCalendar(status=source.status, checkedAt=source.checkedAt, rows=[item], sources=[source])
            with patch.object(self.engine.earnings, "calendar", return_value=calendar):
                client.post(f"{ROOT}/earnings/refresh").raise_for_status()
        refresh(row.model_copy(update={"confirmed": False}))
        refresh(row.model_copy(update={"date": date(2026, 11, 30)}))
        refresh(row.model_copy(update={"vendorUpdatedAt": self.now + timedelta(minutes=1)}))
        refresh(row, check.model_copy(update={"checkedAt": self.now - timedelta(days=2)}))
        self.assertEqual(self.state(client)["history"], [])
        refresh(row)
        refresh(row)
        hit, = self.state(client)["history"]
        self.assertEqual((hit["kind"], hit["earningsDate"]), ("earnings", "2026-12-02"))

    def test_unknown_market_and_invalid_conditions_are_rejected(self):
        client = self.client()
        for payload, code in [
            ({"kind": "price", "instrumentId": MU, "comparison": "lte"}, 422),
            ({"kind": "price", "instrumentId": "XNAS:UNKNOWN", "comparison": "gte", "threshold": 1}, 404),
            ({"kind": "volume", "instrumentId": MU, "comparison": "gte", "threshold": 0}, 422),
            ({"kind": "macro", "seriesId": "UNKNOWN", "comparison": "gte", "threshold": 1}, 422),
            ({"kind": "earnings", "instrumentId": MU, "daysBefore": 31}, 422),
            ({"kind": "earnings", "instrumentId": MU, "threshold": 1, "daysBefore": 1}, 422),
            ({"kind": "probability", "conditionId": DEMO_OPEN, "outcome": "Yes", "comparison": "gte", "threshold": 47}, 422),
            ({"kind": "probability", "conditionId": DEMO_SETTLED, "outcome": "No", "comparison": "lte", "threshold": .5}, 409),
        ]:
            with self.subTest(payload=payload):
                self.assertEqual(client.post(ALERTS, json={"name": "example", **payload}).status_code, code)
        self.assertEqual(self.state(client)["rules"], [])
