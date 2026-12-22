import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app_from_env
from backend.credentials import CredentialStore
from backend.crypto import CryptoMarketProvider, CryptoSource, INSTRUMENTS_BY_ID
from backend.intraday import SessionCache, SessionData, extended_quote, streamed_quote, yahoo_session
from backend.market import EquityCatalog, US_EQUITY_INSTRUMENTS
from backend.market_live import CryptoQuotes, EquityQuotes
from backend.market_vendors import NewsVendors, _RemoteEquity
from backend.models import LatestQuote
from backend.quote_vendors import Finnhub


QQQ = next(item for item in US_EQUITY_INSTRUMENTS if item.symbol == "QQQ")
BTC = INSTRUMENTS_BY_ID["CRYPTO:BTC-USD"]
NOW = datetime(2026, 11, 27, 19, 2, 35, tzinfo=UTC)  # Friday after Thanksgiving, 13:00 ET close.


def stamp(hour, minute, second=0):
    return int(NOW.replace(hour=hour, minute=minute, second=second).timestamp())


def chart(**meta):
    return {"chart": {"result": [{
        "meta": {
            "symbol": "QQQ", "currency": "USD", "dataGranularity": "1m",
            "exchangeTimezoneName": "America/New_York", "regularMarketPrice": 105,
            "regularMarketTime": stamp(18, 0), "previousClose": 100, **meta,
        },
        "timestamp": [
            stamp(14, 30), stamp(14, 29), stamp(17, 59), stamp(18, 0), stamp(8, 58), stamp(19, 1),
            stamp(19, 2), stamp(19, 2, 20), stamp(16, 1), stamp(18, 0), stamp(19, 10),
        ],
        "indicators": {"quote": [{"close": [101, 98, 105, 106, 92, 0, 111, 112, None, 107, 999]}]},
    }]}}


class SessionTest(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.env = self.enterContext(patch.dict(environ, {
            "RICHMAN_RESEARCH_DB": str(folder / "research.sqlite3"),
            "RICHMAN_DATA_MODE": "live", "RICHMAN_EQUITY_VENDORS": "yfinance",
        }, clear=True))
        self.yahoo = self.enterContext(patch("backend.intraday.YfData.get_raw_json", return_value=chart()))

    def test_regular_early_close_premarket_and_after_hours_are_separate(self):
        window = yahoo_session(QQQ, NOW)
        self.assertAlmostEqual(window.quote.dayChangePct, 5)
        self.assertEqual(window.quote.asOf, NOW.replace(hour=18, minute=0, second=0))
        self.assertEqual([(p.phase, p.price, p.asOf.strftime("%H:%M")) for p in window.series.points], [
            ("premarket", 98, "14:30"), ("regular", 101, "14:31"),
            ("regular", 105, "18:00"), ("afterhours", 107, "18:01"),
        ])

    def test_extended_prices_require_a_fresh_completed_minute_in_the_current_session(self):
        instant = NOW.replace(hour=18, minute=1, second=24)
        data = yahoo_session(QQQ, instant)
        after = extended_quote(data, instant)
        self.assertEqual((after.price, after.session), (107, "afterhours"))
        self.assertAlmostEqual(after.dayChangePct, 7)
        self.assertEqual(after.regularClose, data.quote)
        self.assertIsNone(extended_quote(data, instant + timedelta(minutes=2)))
        self.assertIsNone(extended_quote(data, instant - timedelta(seconds=25)))
        self.assertIsNone(extended_quote(data, instant + timedelta(days=1)))
        self.assertIsNone(extended_quote(data, instant + timedelta(days=3)))
        self.assertIsNone(extended_quote(SessionData(), instant))
        self.assertIsNone(extended_quote(yahoo_session(QQQ, instant.replace(hour=16)), instant.replace(hour=16)))

    def test_timestamped_trailing_snapshot_updates_extended_price_without_creating_a_bar(self):
        result = chart()
        row = result["chart"]["result"][0]
        row["timestamp"] = [stamp(17, 59), stamp(18, 0), stamp(19, 2, 20)]
        fields = {key: [105, 107, 108] for key in ("open", "high", "low", "close")}
        row["indicators"]["quote"] = [fields]
        self.yahoo.return_value = result
        data = yahoo_session(QQQ, NOW)
        self.assertEqual([point.price for point in data.series.points], [105, 107])
        price = extended_quote(data, NOW)
        self.assertEqual((price.kind, price.price, price.asOf), ("snapshot", 108, NOW.replace(second=20)))
        self.assertEqual(price.regularClose, data.quote)
        self.assertAlmostEqual(price.dayChangePct, 8)
        self.assertIsNone(extended_quote(data, NOW + timedelta(seconds=76)))
        self.assertIsNone(extended_quote(data, NOW.replace(second=19)))
        self.assertEqual(data.quote.price, 105)

        for bad in (stamp(19, 2), stamp(19, 2, 36), stamp(17, 30, 59), None):
            row["timestamp"][-1] = bad
            self.assertIsNone(yahoo_session(QQQ, NOW).snapshot)
        row["timestamp"][-1] = stamp(19, 2, 20)
        for bad in ([105, 107, 109], [105, 107, None], [105, 107], [105, 107, True], None):
            fields["high"] = bad
            self.assertIsNone(yahoo_session(QQQ, NOW).snapshot)

    def test_premarket_snapshot_before_the_first_minute_never_becomes_a_daily_chart(self):
        result = chart()
        row = result["chart"]["result"][0]
        row["timestamp"] = [stamp(9, 0, 34)]
        row["indicators"]["quote"] = [{key: [102] for key in ("open", "high", "low", "close")}]
        self.yahoo.return_value = result
        start = NOW.replace(hour=9, minute=0)
        data = yahoo_session(QQQ, start)
        self.assertIsNone(data.series)
        self.assertEqual(extended_quote(data, start).session, "premarket")
        self.assertIsNone(extended_quote(data, start).dayChangePct)
        self.assertIsNone(extended_quote(data, start.replace(hour=15)))
        self.assertIsNone(extended_quote(data, start + timedelta(days=1)))

    def test_only_a_confirmed_regular_close_can_anchor_after_hours(self):
        instant = NOW.replace(hour=18, minute=1, second=24)
        data = yahoo_session(QQQ, instant)
        settled = data.quote.model_copy(update={"asOf": data.quote.asOf + timedelta(seconds=1)})
        result = extended_quote(SessionData(series=data.series, quote=settled), instant)
        self.assertEqual(result.regularClose, settled)
        for changes in ({"source": "finnhub"}, {"asOf": data.quote.asOf - timedelta(seconds=1)},
                        {"asOf": data.quote.asOf + timedelta(seconds=31)}, {"asOf": data.quote.asOf - timedelta(days=1)}):
            with self.subTest(changes=changes):
                result = extended_quote(SessionData(series=data.series, quote=settled.model_copy(update=changes)), instant)
                self.assertEqual(result.price, 107)
                self.assertIsNone(result.regularClose)
        self.assertIsNone(extended_quote(SessionData(series=data.series), instant).regularClose)

    def test_trade_boundaries_and_bases_on_a_shortened_session(self):
        instant = NOW.replace(hour=18, minute=1, second=24)
        data = yahoo_session(QQQ, instant)
        def read(at, now=instant, source="yfinance"):
            trade = LatestQuote(price=106, source=source, asOf=at, dayChangePct=0.95)
            return streamed_quote(trade, now, lambda: data)

        closing = instant.replace(minute=0, second=0)
        self.assertIsNone(read(closing))
        self.assertIsNone(read(closing + timedelta(seconds=30)))
        self.assertIsNone(read(instant + timedelta(seconds=1)))
        self.assertIsNone(read(instant, instant + timedelta(seconds=91)))
        self.assertIsNone(read(instant, instant + timedelta(days=1)))
        trade = read(closing + timedelta(seconds=31))
        self.assertEqual((trade.kind, trade.session, trade.regularClose, trade.previousClose),
                         ("trade", "afterhours", data.quote, 100))
        self.assertAlmostEqual(trade.dayChangePct, 6)
        other = read(instant, source="finnhub")
        self.assertIsNone(other.regularClose)
        self.assertIsNone(other.dayChangePct)
        self.assertIsNone(other.previousClose)
        next_day = instant + timedelta(days=3, hours=3)
        self.assertIsNone(read(next_day, next_day).dayChangePct)
        self.assertIsNone(read(next_day, next_day).regularClose)
        before_open = instant.replace(hour=14, minute=29, second=59)
        trade = read(before_open, before_open)
        self.assertEqual((trade.session, trade.previousClose, trade.regularClose), ("premarket", 100, None))
        self.assertIsNone(read(before_open, before_open + timedelta(seconds=1)))
        opening = before_open + timedelta(seconds=1)
        self.assertEqual(read(opening, opening).dayChangePct, 0.95)
        pre = instant.replace(hour=9, minute=0, second=0)
        self.assertIsNone(read(pre - timedelta(seconds=1), pre))
        self.assertIsNone(read(pre + timedelta(days=1), pre + timedelta(days=1)))

    def test_stream_reference_never_blocks_on_an_in_progress_chart_request(self):
        started, release = Event(), Event()

        def delayed(*_):
            started.set()
            release.wait(timeout=3)
            return yahoo_session(QQQ, NOW)

        cache = SessionCache(delayed)
        with ThreadPoolExecutor(max_workers=2) as pool:
            load = pool.submit(cache.get, QQQ)
            try:
                self.assertTrue(started.wait(timeout=1))
                self.assertEqual(pool.submit(cache.peek, QQQ).result(timeout=1), SessionData())
            finally:
                release.set()
            self.assertEqual(load.result(), cache.peek(QQQ))

    def test_premarket_compares_against_the_last_regular_close_across_a_holiday(self):
        instant = NOW.replace(hour=14, minute=29, second=50)
        prior = NOW.replace(day=25, hour=21, minute=0, second=0)
        payload = chart(regularMarketTime=int(prior.timestamp()), regularMarketPrice=100, previousClose=85)
        raw = payload["chart"]["result"][0]
        raw["timestamp"][1] = stamp(14, 28)
        self.yahoo.return_value = payload
        session = yahoo_session(QQQ, instant)
        before = extended_quote(session, instant)
        self.assertEqual((before.session, before.price), ("premarket", 98))
        self.assertIsNone(before.regularClose)
        self.assertAlmostEqual(before.dayChangePct, -2)
        self.assertEqual(session.series.previousClose, 100)
        self.assertIsNone(extended_quote(session, instant + timedelta(seconds=10)))

    def test_quote_endpoint_labels_extended_minutes_without_changing_regular_quotes(self):
        instant = NOW.replace(hour=18, minute=1, second=24)
        path = "/api/v1/instruments/XNAS%3AQQQ/quote"
        with (patch("backend.intraday.datetime", wraps=datetime) as chart_clock,
              patch("backend.market_vendors.datetime", wraps=datetime) as poll_clock):
            chart_clock.now.return_value = poll_clock.now.return_value = instant
            with TestClient(create_app_from_env(credentials=CredentialStore())) as client:
                extended = client.get(path + "?extended=true").raise_for_status().json()
                self.assertEqual((extended["session"], extended["price"]), ("afterhours", 107))
                regular = client.get(path).raise_for_status().json()
                self.assertNotIn("session", regular)
                self.assertEqual(regular["price"], 105)
                self.assertEqual(extended["regularClose"], regular)
                poll_clock.now.return_value = instant + timedelta(minutes=2)
                self.assertEqual(client.get(path + "?extended=true").json(), regular)
        self.yahoo.assert_called_once()

    def test_no_invented_zeros_or_cross_instrument_series(self):
        for mismatch in ({"symbol": "SPY"}, {"currency": "JPY"}, {"exchangeTimezoneName": "UTC"},
                         {"dataGranularity": "1d"}):
            self.yahoo.return_value = chart(**mismatch)
            self.assertEqual(yahoo_session(QQQ, NOW), SessionData())
        self.yahoo.return_value = chart(previousClose=0)
        self.assertIsNone(yahoo_session(QQQ, NOW).quote.dayChangePct)
        self.yahoo.return_value = chart(regularMarketTime=stamp(19, 4))
        self.assertIsNone(yahoo_session(QQQ, NOW).quote)
        self.yahoo.return_value = chart()
        self.yahoo.return_value["chart"]["result"][0]["timestamp"].pop()
        self.assertIsNone(yahoo_session(QQQ, NOW).series)

    def test_chart_and_poll_share_one_fetch_and_do_not_expose_other_sessions(self):
        api = "/api/v1/instruments/XNAS%3AQQQ/"
        with patch("backend.intraday.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            with TestClient(create_app_from_env(credentials=CredentialStore())) as client:
                result = client.get(api + "intraday").raise_for_status().json()
                self.assertEqual(result["instrumentId"], "XNAS:QQQ")
                self.assertEqual(result["sessionDate"], "2026-11-27")
                self.assertEqual(result["intervalMinutes"], 1)
                self.assertEqual(result["points"][-1]["asOf"], "2026-11-27T18:01:00Z")
                self.assertEqual(client.get(api + "quote").raise_for_status().json()["price"], 105)
                self.assertEqual(client.get("/api/v1/instruments/NOT%3AREAL/intraday").status_code, 404)
        self.yahoo.assert_called_once()

    def test_offline_and_missing_provider_do_not_start_another_feed(self):
        for mode, order in (("demo", ""), ("live", "finnhub")):
            self.env.update(RICHMAN_DATA_MODE=mode, RICHMAN_EQUITY_VENDORS=order)
            with TestClient(create_app_from_env(credentials=CredentialStore())) as client:
                self.assertIsNone(client.get("/api/v1/instruments/XNAS:QQQ/intraday").raise_for_status().json())
                if mode == "demo":
                    self.assertIsNone(client.get("/api/v1/instruments/CRYPTO:BTC-USD/intraday").raise_for_status().json())
        self.yahoo.assert_not_called()

    def test_concurrent_requests_and_failures_are_bounded_and_retry(self):
        reader = Mock(side_effect=[OSError(), SessionData(quote=LatestQuote(
            source="yfinance", price=58, asOf=NOW, dayChangePct=None))])
        cache = SessionCache(reader, clock=lambda: NOW)
        with patch("backend.intraday.monotonic", return_value=0) as timer:
            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual(list(pool.map(cache.get, [QQQ] * 20)), [SessionData()] * 20)
            reader.assert_called_once()
            timer.return_value = 15
            self.assertEqual(cache.get(QQQ).quote.price, 58)
            self.assertEqual(reader.call_count, 2)

    def test_one_slow_instrument_never_blocks_another_or_duplicates_the_same_fetch(self):
        second = next(item for item in US_EQUITY_INSTRUMENTS if item.symbol == "AAPL")
        for service in ("daily", "news", "quote", "session"):
            with self.subTest(service=service), ThreadPoolExecutor(max_workers=3) as pool:
                started, release = Event(), Event()
                calls = []

                def read(item, *_):
                    calls.append(item.id)
                    if item == QQQ:
                        started.set()
                        release.wait(timeout=6)
                    if service == "quote":
                        return LatestQuote(source="finnhub", price=102, asOf=NOW, dayChangePct=None)
                    if service == "session":
                        return SessionData()
                    return []

                if service == "daily":
                    remote = _RemoteEquity("yfinance", read, EquityCatalog())
                    fetch = lambda inst: remote.snapshot(inst.id)
                elif service == "news":
                    vendor = NewsVendors(("yfinance",), {"yfinance": read}, None)
                    fetch = lambda inst: vendor._read("yfinance", inst, None, None)
                elif service == "quote":
                    provider = Finnhub("synthetic")
                    self.enterContext(patch.object(provider, "_load_quote", side_effect=read))
                    fetch = provider.latest_quote
                else:
                    fetch = SessionCache(read, clock=lambda: NOW).get
                pending = pool.submit(fetch, QQQ)
                try:
                    self.assertTrue(started.wait(timeout=2))
                    duplicate = pool.submit(fetch, QQQ)
                    self.assertIsNotNone(pool.submit(fetch, second).result(timeout=2))
                    self.assertFalse(pending.done())
                finally:
                    release.set()
                self.assertEqual(pending.result(), duplicate.result())
                self.assertEqual(calls, [QQQ.id, second.id])

    def test_slow_exchange_chart_does_not_block_an_independent_crypto_exchange(self):
        started, release = Event(), Event()

        def blocked(*_):
            started.set()
            release.wait(timeout=6)
            return []

        sources = [
            CryptoSource("coinbase", "USD", lambda *_: [], intraday=blocked),
            CryptoSource("okx", "USDT", lambda *_: []),
        ]
        market = CryptoMarketProvider(sources, clock=lambda: NOW)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(market.intraday_series, BTC)
            try:
                self.assertTrue(started.wait(timeout=2))
                ether = pool.submit(market.snapshot, "CRYPTO:ETH-USDT").result(timeout=2)
                self.assertEqual(ether.market_meta.source, "okx")
                self.assertFalse(pending.done())
            finally:
                release.set()
            self.assertIsNone(pending.result())

    def test_crypto_midnight_does_not_reuse_yesterday_or_poll_before_first_close(self):
        midnight = NOW.replace(hour=0, minute=0, second=0) + timedelta(days=1)
        now = midnight - timedelta(seconds=2)
        boundary = int(midnight.timestamp()) * 1000
        exchange = Mock(return_value=[[boundary - 600_000, 0, 0, 0, 112], [boundary, 0, 0, 0, 126]])
        provider = CryptoMarketProvider([
            CryptoSource("coinbase", "Coinbase Exchange", lambda *_: [], intraday=exchange)
        ], clock=lambda: now)
        with patch("backend.intraday.monotonic", return_value=0) as elapsed:
            self.assertEqual(provider.intraday_series(BTC).points[-1].price, 112)
            now = midnight
            self.assertIsNone(provider.intraday_series(BTC))
            elapsed.return_value = 301
            now = midnight + timedelta(minutes=4, seconds=59)
            self.assertIsNone(provider.intraday_series(BTC))
            exchange.assert_called_once()
            now = midnight + timedelta(minutes=5)
            series = provider.intraday_series(BTC)
            self.assertEqual(series.sessionDate, midnight.date())
            self.assertEqual([point.price for point in series.points], [126])

    def test_crypto_keeps_utc_bars_from_one_exchange_and_drops_unfinished_candles(self):
        boundary = stamp(0, 0) * 1000
        rows = [[boundary + offset * 60000, 0, 0, 0, price] for offset, price in [
            (-5, 125), (0, 126), (5, 120), (5, 121), (6, 400), (10, 0), (19 * 60, 55),
        ]]
        provider = CryptoMarketProvider([
            CryptoSource("coinbase", "Coinbase Exchange", lambda *args: [], intraday=lambda *args: rows)
        ], clock=lambda: NOW)
        series = provider.intraday_series(BTC)
        self.assertEqual(series.source, "coinbase")
        self.assertEqual(series.previousClose, 125)
        self.assertEqual([point.price for point in series.points], [126, 121])
        self.assertEqual(series.points[-1].asOf.minute, 10)
        self.assertTrue(all(point.phase == "utc" for point in series.points))


class ClockTest(IsolatedAsyncioTestCase):
    async def test_future_ticks_cannot_poison_equity_or_crypto_shared_cache(self):
        def price(value, ahead):
            return LatestQuote(price=value, asOf=NOW + timedelta(seconds=ahead), source="test", dayChangePct=None)

        async def equity(*_):
            yield "QQQ", price(999, 36)
            yield "QQQ", price(120, 0)
            await asyncio.Event().wait()

        async def crypto(*_):
            yield price(999, 36)
            yield price(150, 0)
            await asyncio.Event().wait()

        stocks = EquityQuotes(("QQQ",), CredentialStore(), clock=lambda: NOW)
        coins = CryptoQuotes(clock=lambda: NOW)
        with patch("backend.market_live._equity_feed", equity), patch("backend.market_live._crypto_ticks", crypto):
            async with asyncio.timeout(2), aclosing(stocks.updates("QQQ", order=("yfinance",))) as a, \
                    aclosing(coins.updates(BTC, order=("coinbase",))) as b:
                self.assertEqual((await anext(a)).price, 120)
                self.assertEqual((await anext(b)).price, 150)
