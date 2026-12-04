from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.market import IntradayPrice, MarketData, US_EQUITY_INSTRUMENTS, equity_calendar, last_completed_equity_session
from backend.models import DailyBar, SourceMeta
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
PREDICTIONS = f"{ROOT}/lab/predictions"
MU, NVDA, AMD = "XNAS:MU", "XNAS:NVDA", "XNAS:AMD"


def october(day, hour, minute=0):
    return datetime(2026, 10, day, hour, minute, tzinfo=UTC)


def daily(day, opening, close, *, high=None):
    return DailyBar(sessionDate=october(day, 20).date(), open=opening, close=close,
                    high=max(opening, close) if high is None else high, low=min(close, opening), volume=100)


class ExecutionPrices:
    histories = {
        MU: [daily(8, 100, 100), daily(9, 126, 114), daily(12, 102, 94), daily(13, 104, 108)],
        NVDA: [daily(8, 180, 180), daily(9, 250, 198, high=203)],
        AMD: [daily(8, 180, 180), daily(12, 196, 198)],
    }

    def __init__(self):
        self.now = october(9, 12, 55)
        self.mu_quote = None

    def instruments(self):
        return tuple(row for row in US_EQUITY_INSTRUMENTS if row.id in self.histories)

    def snapshot(self, instrument):
        calendar = equity_calendar(self.now.year)
        expected = last_completed_equity_session(calendar, self.now)
        bars = [bar for bar in self.histories[instrument] if bar.sessionDate <= expected]
        latest = bars[-1].sessionDate
        through = calendar.session_close(latest).to_pydatetime()
        return MarketData(bars, (), SourceMeta(source="alpaca", status="fresh" if latest == expected else "stale",
                                              through=through, fetchedAt=self.now),
                          SourceMeta(source="none", status="empty", through=None, fetchedAt=None))

    def intraday(self, instrument):
        return self.mu_quote if instrument == MU else None


class PredictionExecutionTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_POLYMARKET_MODE": "demo"}, clear=True))
        self.database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.prices = ExecutionPrices()

    def app(self):
        app = create_app(provider=self.prices, research_store=ResearchStore(self.database))
        app.state.research.now = lambda: self.prices.now
        app.state.research.intraday = self.prices.intraday
        return app

    def predict(self, client, **fields):
        draft = {"instrumentId": MU, "horizon": 1, "direction": "bullish", "probability": 0.75, **fields}
        return client.post(PREDICTIONS, json=draft).raise_for_status().json()["prediction"]

    def archive_quote(self, client, available_at, quoted_at, price):
        self.prices.now = available_at
        self.prices.mu_quote = IntradayPrice(quoted_at, price)
        report = client.post(f"{ROOT}/run", json={"period": "intraday"}).raise_for_status().json()
        return next(mark["evidenceId"] for mark in report["marks"] if mark["id"] == f"{MU}:intraday")

    def test_provider_recovery_keeps_original_prediction_source_and_intraday_baseline(self):
        original = self.prices.snapshot
        recovered = False
        source_reads = []

        def current(asset):
            data = original(asset)
            if recovered:
                return replace(data, market_meta=data.market_meta.model_copy(update={"source": "yfinance"}))
            return data

        def snapshot_from(asset, vendor):
            source_reads.append((asset, vendor))
            return original(asset) if vendor == "alpaca" else None

        self.prices.snapshot = current
        self.prices.snapshot_from = snapshot_from
        with TestClient(self.app()) as client:
            prediction = self.predict(client)
            recovered = True
            evidence_id = self.archive_quote(client, october(9, 16, 21), october(9, 16, 5), 116)
            self.assertEqual(client.get(f"{ROOT}/evidence/{evidence_id}").json()["source"], "alpaca")
            self.prices.now = october(9, 21)
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            result = client.get(f"{PREDICTIONS}/{prediction['id']}").raise_for_status().json()
        self.assertEqual(result["status"], "evaluated")
        self.assertEqual((result["evaluation"]["source"], result["evaluation"]["endClose"]), ("alpaca", 114))
        self.assertEqual(source_reads, [(MU, "alpaca"), (MU, "alpaca")])

    def test_first_quote_and_specified_close_use_archived_entry_and_keep_target(self):
        with TestClient(self.app()) as client:
            premarket = [self.predict(client, executionRule="first_quote", feeBpsPerSide=40, direction=direction)
                         for direction in ("bullish", "bearish")]
            pre_ref = self.archive_quote(client, october(9, 13, 48), october(9, 13, 32), 121)
            self.prices.now = october(9, 16, 5)
            intraday = [self.predict(client, executionRule="first_quote", feeBpsPerSide=75, direction=direction)
                        for direction in ("bullish", "bearish")]
            specified = [self.predict(client, executionRule="specified_close", executionCloseDate="2026-10-09",
                                      horizon=2, feeBpsPerSide=75, direction=direction)
                         for direction in ("bullish", "bearish")]
            at_expiry = self.predict(client, executionRule="specified_close", executionCloseDate="2026-10-12", feeBpsPerSide=75)
            self.archive_quote(client, october(9, 16, 21), october(9, 16, 5), 116)
            session_ref = self.archive_quote(client, october(9, 16, 23), october(9, 16, 7), 117)
            self.archive_quote(client, october(9, 16, 25), october(9, 16, 9), 118)

        with TestClient(self.app()) as restarted:
            self.prices.now = october(13, 21)
            restarted.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()

        cases = (
            (premarket, "first_quote", "2026-10-09T13:32:00Z", 121, 114, pre_ref, 40, 0.14),
            (intraday, "first_quote", "2026-10-09T16:07:00Z", 117, 94, session_ref, 75, -0.06),
            (specified, "specified_close", "2026-10-09T20:00:00Z", 114, 108, None, 75, 0.08),
        )
        with TestClient(self.app()) as restarted:
            for forecasts, rule, entry_at, entry, end, evidence_id, bps, target in cases:
                for forecast, sign in zip(forecasts, (1, -1), strict=True):
                    with self.subTest(rule=rule, entry_at=entry_at, direction=forecast["direction"]):
                        record = restarted.get(f"{PREDICTIONS}/{forecast['id']}").raise_for_status().json()
                        self.assertEqual((record["status"], record["prediction"], forecast["executionRule"]), ("evaluated", forecast, rule))
                        if rule == "specified_close":
                            self.assertEqual(forecast["executionCloseAt"], entry_at)
                        result = record["evaluation"]
                        self.assertEqual((result["entryClose"], result["endClose"], result["returnRatio"]), (100, end, target))
                        hit = target * sign > 0
                        self.assertEqual((result["hit"], result["brierScore"]), (hit, (0.75 - hit) ** 2))
                        fill = result["simulation"]
                        self.assertIsNone(result["simulationUnavailableReason"])
                        self.assertEqual((fill["entryAt"], fill["entryPrice"], fill["entryEvidenceId"]), (entry_at, entry, evidence_id))
                        fee = (entry + end) * bps / (10_000 * entry)
                        self.assertAlmostEqual(fill["feeRatio"], fee)
                        self.assertAlmostEqual(fill["netReturnRatio"], sign * (end - entry) / entry - fee)
                        if evidence_id:
                            item = restarted.get(f"{ROOT}/evidence/{evidence_id}").raise_for_status().json()
                            self.assertEqual((item["observedAt"], item["value"], item["instruments"]), (entry_at, entry, [MU]))
            result = restarted.get(f"{PREDICTIONS}/{at_expiry['id']}").raise_for_status().json()["evaluation"]
            self.assertEqual((result["simulation"]["entryAt"], result["simulation"]["entryPrice"]), (result["endAt"], 94))
            self.assertAlmostEqual(result["simulation"]["netReturnRatio"], -0.015)

    def test_rejects_invalid_or_out_of_window_close_before_saving(self):
        with TestClient(self.app()) as client:
            draft = {"instrumentId": MU, "horizon": 1, "direction": "bullish", "probability": 0.75, "executionRule": "specified_close"}
            for overrides, expected in (
                ({"executionCloseDate": "2026-10-12"}, "prediction_execution_close_outside_window"),
                ({"executionCloseDate": "2026-10-08"}, "prediction_execution_close_outside_window"),
                ({"executionCloseDate": "2026-10-10"}, "prediction_execution_close_invalid"),
                ({}, "prediction_execution_close_invalid"),
                ({"executionRule": "first_quote", "executionCloseDate": "2026-10-09"}, "prediction_execution_close_unexpected"),
            ):
                with self.subTest(fields=overrides):
                    response = client.post(PREDICTIONS, json={**draft, **overrides})
                    self.assertEqual((response.status_code, response.json()), (422, {"detail": expected}))
            self.assertEqual(client.get(f"{ROOT}/lab").raise_for_status().json()["predictions"], [])

    def test_missing_or_invalid_entry_keeps_scoring_and_records_the_reason(self):
        with TestClient(self.app()) as client:
            forecasts = (
                (self.predict(client, instrumentId=NVDA, executionRule="first_quote"), "quote_missing"),
                (self.predict(client, instrumentId=NVDA), "open_invalid"),
                (self.predict(client, instrumentId=AMD, horizon=2), "open_missing"),
                (self.predict(client, instrumentId=AMD, horizon=2, executionRule="specified_close",
                              executionCloseDate="2026-10-09"), "close_unavailable"),
            )
            self.prices.now = october(12, 21)
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()

        with TestClient(self.app()) as restarted:
            for forecast, reason in forecasts:
                with self.subTest(reason=reason):
                    record = restarted.get(f"{PREDICTIONS}/{forecast['id']}").raise_for_status().json()
                    self.assertEqual(record["status"], "evaluated")
                    result = record["evaluation"]
                    self.assertEqual((result["entryClose"], result["endClose"], result["returnRatio"], result["hit"], result["brierScore"]),
                                     (180, 198, 0.10, True, 0.0625))
                    self.assertIsNone(result["simulation"])
                    self.assertEqual(result["simulationUnavailableReason"], reason)
                    if forecast["instrumentId"] == AMD:
                        self.assertIsNone(result["maxAdverseExcursionRatio"])
            stats = restarted.get(f"{ROOT}/lab").raise_for_status().json()["statistics"]
            self.assertEqual((stats["evaluatedCount"], stats["hitRate"], stats["brierScore"]), (4, 1, 0.0625))
