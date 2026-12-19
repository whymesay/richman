from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from exchange_calendars import get_calendar

from backend.equity_session_cache import EquitySessionCache
from backend.market import EQUITY_BAR_DELAY, HISTORY_SESSIONS, EquityCatalog
from backend.models import DailyBar
from backend.stock_cache import CachedFeed


class EquitySessionCacheTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "private" / "daily.sqlite3"
        self.item = EquityCatalog()["XNAS:AAPL"]
        self.now = datetime(2026, 11, 27, 19, tzinfo=UTC)
        calendar = get_calendar("XNYS")
        self.dates = list(calendar.sessions_window("2026-11-27", -HISTORY_SESSIONS).date)
        self.ready = calendar.session_close("2026-11-27").to_pydatetime() + EQUITY_BAR_DELAY
        self.rows = [DailyBar(sessionDate=d, open=23, high=25, low=21, close=24, volume=None) for d in self.dates]
        self.cache = EquitySessionCache(self.path, "finnhub", "credential-1")

    def read(self, cache=None, item=None, dates=None):
        return (cache or self.cache).read(item or self.item, dates or self.dates, self.ready, self.now)

    def test_identity_calendar_boundaries_and_out_of_order_writes(self):
        expected = CachedFeed(self.now, self.rows)
        self.cache.save(self.item, self.dates, expected)
        self.cache.save(self.item, self.dates, CachedFeed(self.ready, self.rows))
        self.assertEqual(self.read(), expected)
        self.assertIsNone(self.read(EquitySessionCache(self.path, "finnhub", "credential-2")))
        self.assertIsNone(self.read(EquitySessionCache(self.path, "alpha_vantage", "credential-1")))
        self.assertIsNone(self.read(item=self.item.model_copy(update={"symbol": "OTHER"})))
        self.assertIsNone(self.read(dates=[self.dates[1], *self.dates[1:]]))
        self.assertIsNone(self.read(dates=[*self.dates[:-1], self.dates[-1] + timedelta(days=3)]))
        self.assertNotIn(b"credential-1", self.path.read_bytes())

    def test_same_session_requires_release_delay_and_never_uses_future_acquisition(self):
        for instant, usable in ((self.ready - timedelta(microseconds=1), False), (self.ready, True),
                                (self.now, True), (self.now + timedelta(microseconds=1), False)):
            self.cache.save(self.item, self.dates, CachedFeed(instant, self.rows))
            self.assertEqual(self.read() is not None, usable)

    def test_partial_bad_or_unwritable_cache_has_no_effect_on_data(self):
        for rows in (self.rows[:-1], list(reversed(self.rows)),
                     [self.rows[0].model_copy(update={"high": 12}), *self.rows[1:]]):
            self.cache.save(self.item, self.dates, CachedFeed(self.now, rows))
            self.assertIsNone(self.read())
            self.assertFalse(self.path.exists())
        self.path.mkdir(parents=True)
        self.cache.save(self.item, self.dates, CachedFeed(self.now, self.rows))
        self.assertIsNone(self.read())
