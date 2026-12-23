"""A later pull can lose the current close without invalidating earlier observations."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from exchange_calendars import get_calendar

from backend.crypto import CRYPTO_INSTRUMENTS
from backend.market import HISTORY_SESSIONS, US_EQUITY_INSTRUMENTS, MarketData, overview_for, with_archived_market
from backend.models import DailyBar, News, SourceMeta
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DemoPolymarket
from backend.research import ResearchEngine
from backend.research_sources import SourceBatch
from backend.research_store import ResearchStore
from scripts.check_research_archive import audit


EQUITY = next(item for item in US_EQUITY_INSTRUMENTS if item.symbol == "QQQ")
COIN = next(item for item in CRYPTO_INSTRUMENTS if item.id == "CRYPTO:BTC-USD")
CLOSE = datetime(2026, 12, 22, 21, tzinfo=UTC)


def sample(instrument, close, *, lost=False, news=False):
    if instrument == EQUITY:
        days = list(get_calendar("XNYS").sessions_window(close.date().isoformat(), -HISTORY_SESSIONS).date)
        source = "yfinance"
    else:
        days = [close.date() - timedelta(days=count) for count in range(7, 0, -1)]
        source = "coinbase"
    through = close - timedelta(days=1) if lost else close
    stamp = close + timedelta(minutes=45 if lost else 20)
    bars = [DailyBar(sessionDate=day, open=100, high=106, low=99, close=100 + index % 6, volume=index + 1)
            for index, day in enumerate(days[:-1] if lost else days)]
    headlines = [News(id="new", title="After the close", publisher="Test", url="https://example.org/item",
                      publishedAt=stamp)] if news else []
    return overview_for(instrument, MarketData(
        bars=bars, news=headlines,
        market_meta=SourceMeta(source=source, status="stale" if lost else "fresh", through=through, fetchedAt=stamp),
        news_meta=SourceMeta(source="wire", status="fresh" if news else "empty", through=None, fetchedAt=stamp),
    ))


class SessionRecoveryTest(IsolatedAsyncioTestCase):
    def setUp(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "session.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_RESEARCH_DB": str(database), "RICHMAN_RESEARCH_INSTRUMENTS": EQUITY.id,
        }, clear=True))
        self.store = ResearchStore(database)
        self.addCleanup(self.store.close)
        self.now = CLOSE + timedelta(minutes=21)
        self.markets = PredictionMarkets(DemoPolymarket(), now=lambda: self.now)
        self.fresh = sample(EQUITY, CLOSE)
        self.partial = sample(EQUITY, CLOSE, lost=True, news=True)
        self.provider = Mock(return_value=self.fresh)
        self.engine = ResearchEngine(self.store, {EQUITY.id: EQUITY, COIN.id: COIN}, self.provider,
                                     clock=lambda: self.now, sources=Mock(collect=Mock(return_value=SourceBatch())))

    async def test_recover_the_entire_window_preserving_indicators_timestamps_and_new_news(self):
        original = await self.engine.run("close", self.markets)
        self.now += timedelta(minutes=25)
        self.provider.return_value = self.partial
        # Simulate a report from an earlier client that already recorded the older window.
        with patch.object(self.engine, "_recover_session", return_value=None):
            degraded = await self.engine.run("close", self.markets)
        self.now += timedelta(minutes=1)
        self.assertEqual(degraded.marks[0].status, "stale")
        updated = await self.engine.run("close", self.markets)
        restored = self.store.report_snapshot(updated.id, EQUITY.id)
        expected = sample(EQUITY, CLOSE, news=True)
        self.assertEqual(restored.bars, self.fresh.bars)
        self.assertEqual(restored.indicators, self.fresh.indicators)
        self.assertIsNotNone(restored.indicators[0].sma50)
        self.assertEqual(restored.marketMeta, self.fresh.marketMeta)
        self.assertEqual((restored.news, restored.newsMeta), (self.partial.news, self.partial.newsMeta))
        self.assertNotEqual(restored.snapshotId, self.partial.snapshotId)
        self.assertNotEqual(restored.snapshotId, self.fresh.snapshotId)
        self.assertTrue(all(restored.snapshotId in row.id for row in restored.evidence))
        self.assertEqual(restored.bars, expected.bars)
        self.assertEqual(updated.marks[0], original.marks[0])
        self.assertTrue(any("QQQ（2026-12-22）" in line for line in updated.limitations))
        self.assertEqual(self.store.report_snapshot(degraded.id, EQUITY.id), self.partial)
        self.assertEqual(self.store.report_snapshot(original.id, EQUITY.id), self.fresh)

    async def test_do_not_relabel_an_old_or_different_feed_or_use_a_future_observation(self):
        await self.engine.run("close", self.markets)
        self.now += timedelta(minutes=25)
        self.assertIsNotNone(self.engine._recover_session(self.partial))
        for attrs in ({"source": "demo"}, {"source": "other"}, {"venue": "other"}, {"status": "fresh"}):
            meta = self.partial.marketMeta.model_copy(update=attrs)
            self.assertIsNone(self.engine._recover_session(self.partial.model_copy(update={"marketMeta": meta})))
        self.now = CLOSE + timedelta(minutes=20)
        self.assertIsNone(self.engine._recover_session(self.partial))
        self.now += timedelta(days=1)
        self.assertIsNone(self.engine._recover_session(self.partial))
        self.now = CLOSE + timedelta(minutes=50)
        with self.store.connect() as db:
            db.execute("UPDATE market_snapshot SET data=data || ' '")
        self.assertIsNone(self.engine._recover_session(self.partial))

    def test_reject_splits_gaps_and_misaligned_indicators(self):
        corrected = self.partial.model_copy(deep=True)
        corrected.bars[-1].close /= 2
        self.assertIsNone(with_archived_market(corrected, self.fresh))
        incomplete = self.fresh.model_copy(deep=True)
        del incomplete.bars[20]
        self.assertIsNone(with_archived_market(self.partial, incomplete))
        del incomplete.indicators[20]
        self.assertIsNone(with_archived_market(self.partial, incomplete))

    async def test_utc_crypto_day_expires_at_next_midnight(self):
        close = datetime(2026, 12, 23, tzinfo=UTC)
        self.now = close + timedelta(hours=1)
        self.engine.assets = [COIN.id]
        self.provider.return_value = sample(COIN, close)
        await self.engine.run("close", self.markets)
        partial = sample(COIN, close, lost=True)
        self.assertEqual(self.engine._recover_session(partial).bars[-1].sessionDate, CLOSE.date())
        self.now += timedelta(days=1)
        self.assertIsNone(self.engine._recover_session(partial))

    async def test_audit_is_read_only_and_does_not_present_empty_queue_as_a_verified_run(self):
        self.provider.return_value = self.partial
        self.now += timedelta(minutes=25)
        report = await self.engine.run("close", self.markets)
        with self.assertRaisesRegex(ValueError, "read_only_required"):
            audit(self.store, report.id)
        reader = ResearchStore(self.store.path, read_only=True)
        self.addCleanup(reader.close)
        result = audit(reader, report.id)
        self.assertEqual(result["issues"]["non_fresh_mark"], 1)
        self.assertEqual(result["issues"]["report_model"], 1)
        self.assertEqual(result["topics"], 0)
        self.assertNotIn(self.partial.news[0].title, str(result))
        self.assertEqual(self.store.report_snapshot(report.id, EQUITY.id), self.partial)

    async def test_a_ticker_tag_alone_does_not_promote_an_unrelated_article_to_a_signal(self):
        self.now += timedelta(hours=1)
        snapshot = self.partial.model_copy(deep=True)
        snapshot.newsMeta.source = "yfinance"
        snapshot.news[0].title = "A retailer's new running shoe"
        for index, title in enumerate(("QQQ fund holdings", "Nasdaq 100 closes lower")):
            news = News(id=f"n{index}", title=title, url=f"https://example.org/selected/{index}",
                        publisher="Synthetic", publishedAt=snapshot.news[0].publishedAt)
            snapshot.news.append(news)
        self.provider.return_value = snapshot
        report = await self.engine.run("close", self.markets)
        self.assertEqual({item.title for item in report.evidence if item.kind == "news"},
                         {"QQQ fund holdings", "Nasdaq 100 closes lower"})
        self.assertNotIn("running shoe", report.model_dump_json())
        self.assertEqual(self.store.report_snapshot(report.id, EQUITY.id).news, snapshot.news)
