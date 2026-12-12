from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.demo import DEMO_LAST_CLOSE, DemoUsEquityProvider
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
QQQ, SPY, AMD, MSFT = "XNAS:QQQ", "ARCX:SPY", "XNAS:AMD", "XNAS:MSFT"
BTC, ETH = "CRYPTO:BTC-USD", "CRYPTO:ETH-USD"
ETH_USDT = "CRYPTO:ETH-USDT"


class ResearchScreenerTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_RESEARCH_INSTRUMENTS": f"{QQQ},{SPY},{BTC},{ETH}",
        }, clear=True))
        directory = self.enterContext(TemporaryDirectory())
        self.provider = DemoUsEquityProvider()
        self.now = datetime(2026, 12, 1, 17, tzinfo=UTC)
        store = ResearchStore(Path(directory) / "research.sqlite3")
        app = create_app(self.provider, crypto_provider=CryptoMarketProvider(), research_store=store)
        app.state.research.now = lambda: self.now
        self.client = self.enterContext(TestClient(app))

    def market(self, instrument, *, source="yfinance", limit=None, remove=None, status="fresh"):
        snapshot = self.provider.snapshot(instrument)
        bars = [bar for bar in snapshot.bars if bar.sessionDate != remove]
        if limit is not None:
            bars = bars[:limit]
        meta = snapshot.market_meta.model_copy(update={
            "source": source, "status": status, "through": self.now if bars else None, "fetchedAt": self.now,
        })
        self.provider._snapshots[instrument] = replace(snapshot, bars=bars, market_meta=meta)

    def run_report(self):
        return self.client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()

    def screener(self):
        result = self.client.get(f"{ROOT}/screener").raise_for_status().json()
        return result, {row["instrumentId"]: row for row in result["rows"]}

    def test_uses_saved_watchlist_and_report_assets_with_frozen_evidence(self):
        blank, missing = self.screener()
        self.assertIsNone(blank["reportId"])
        self.assertEqual(set(missing), {QQQ, SPY, BTC, ETH})
        self.assertTrue(all(row["status"] == "unavailable" for row in missing.values()))
        self.client.post(f"{ROOT}/settings/watchlist", json={"instrumentId": AMD}).raise_for_status()
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": MSFT, "quantity": 1}).raise_for_status()
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": ETH_USDT, "quantity": 1}).raise_for_status()
        self.market(QQQ)
        self.market(SPY, source="massive")
        report = self.run_report()
        result, rows = self.screener()
        self.assertEqual((result["reportId"], result["reportCreatedAt"]), (report["id"], report["createdAt"]))
        self.assertEqual(set(rows), {QQQ, SPY, AMD, MSFT, BTC, ETH, ETH_USDT})
        qqq = rows[QQQ]
        self.assertEqual((qqq["status"], qqq["sessionDate"], qqq["benchmarkId"]), ("fresh", "2026-11-30", SPY))
        self.assertAlmostEqual(qqq["relative20Pp"], qqq["return20Pct"] - rows[SPY]["return20Pct"])
        self.assertAlmostEqual(rows[ETH]["relative20Pp"], rows[ETH]["return20Pct"] - rows[BTC]["return20Pct"])
        for pair in (BTC, ETH, ETH_USDT):
            with self.subTest(pair=pair):
                self.assertEqual(rows[pair]["relativeVolume20"], 1)
                self.assertTrue(0 <= rows[pair]["rsi14"] <= 100)
                self.assertIsInstance(rows[pair]["aboveSma50"], bool)
        self.assertIsNone(rows[ETH_USDT]["benchmarkId"])
        self.assertIsNotNone(rows[ETH_USDT]["return20Pct"])
        self.assertIsNotNone(qqq["relativeVolume20"])
        self.assertIsNotNone(qqq["rsi14"])
        self.assertIsInstance(qqq["aboveSma50"], bool)
        evidence = self.client.get(f"{ROOT}/evidence/{qqq['evidenceId']}", params={"reportId": result["reportId"]})
        self.assertEqual(evidence.raise_for_status().json()["eventDate"], qqq["sessionDate"])

        self.market(QQQ, source="yfinance", limit=0, status="unavailable")
        self.now += timedelta(hours=6)
        _, frozen = self.screener()
        self.assertEqual(frozen[QQQ]["status"], "stale")
        self.assertEqual(frozen[QQQ]["evidenceId"], qqq["evidenceId"])
        self.run_report()
        _, unavailable = self.screener()
        self.assertEqual(unavailable[QQQ]["status"], "unavailable")
        self.assertIsNone(unavailable[QQQ]["return20Pct"])
        self.assertIsNone(unavailable[QQQ]["evidenceId"])

    def test_gaps_unmatched_close_dates_and_demo_boundaries_hide_relative_returns(self):
        self.market(QQQ)
        self.run_report()
        _, rows = self.screener()
        self.assertIsNotNone(rows[QQQ]["return20Pct"])
        self.assertIsNone(rows[QQQ]["relative20Pp"])

        self.now += timedelta(minutes=1)
        self.market(SPY, limit=-1, status="stale")
        self.run_report()
        _, rows = self.screener()
        self.assertEqual((rows[SPY]["status"], rows[SPY]["sessionDate"]), ("stale", "2026-11-27"))
        self.assertIsNotNone(rows[SPY]["return20Pct"])
        self.assertIsNone(rows[QQQ]["relative20Pp"])

        self.now += timedelta(minutes=1)
        lookback = self.provider.snapshot(QQQ).bars[-8].sessionDate
        self.assertLess(lookback, DEMO_LAST_CLOSE.date())
        self.market(QQQ, remove=lookback)
        self.run_report()
        _, rows = self.screener()
        self.assertIsNotNone(rows[QQQ]["return5Pct"])
        self.assertIsNone(rows[QQQ]["return20Pct"])
        self.assertIsNone(rows[QQQ]["relative20Pp"])
