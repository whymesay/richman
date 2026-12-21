import json
from concurrent.futures import ThreadPoolExecutor
from csv import DictReader
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from os import environ, getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from exchange_calendars import get_calendar
from fastapi.testclient import TestClient
from urllib3 import HTTPResponse
from urllib3.exceptions import ReadTimeoutError

from backend.alpaca_stocks import AlpacaUsEquityProvider
from backend.app import create_app
from backend.demo import demo_brief
from backend.market import last_completed_equity_session
from backend.market_vendors import equity_and_news_from_env
from backend.massive_stocks import MassiveUsEquityProvider


AAPL = "XNAS:AAPL"
IBM = "XNYS:IBM"
ET = ZoneInfo("America/New_York")


def aggregate(day: date, close: float) -> dict:
    start = datetime.combine(day, time.min, ET)
    return {"t": int(start.timestamp() * 1000), "o": close, "h": close + 1, "l": close - 1, "c": close, "v": 123456}


def reply(results: list | dict, *, next_url: str | None = None) -> HTTPResponse:
    payload = {"status": "OK", "results": results}
    if next_url is not None:
        payload["next_url"] = next_url
    return HTTPResponse(body=json.dumps(payload).encode(), status=200)


def alpaca_page(symbol, bars, next_token=None):
    return HTTPResponse(body=json.dumps({"bars": {symbol: bars}, "next_page_token": next_token}).encode(), status=200)


class MassiveStocksTest(TestCase):
    def setUp(self) -> None:
        self.origin = self.now = datetime(2026, 11, 27, 16, 30, tzinfo=UTC)
        self.calendar = get_calendar("XNYS")
        self.db = Path(self.enterContext(TemporaryDirectory())) / "massive.sqlite3"
        self.calls = []
        self.respond = self.upstream
        self.enterContext(patch("urllib3.PoolManager.request", side_effect=self.capture))
        self.provider = self.make_provider()

    def make_provider(self, key: str = "test-key") -> MassiveUsEquityProvider:
        return MassiveUsEquityProvider(
            key, self.db, clock=lambda: self.now, ticks=lambda: (self.now - self.origin).total_seconds(),
        )

    def capture(self, method, url, *, fields, headers, retries, redirect):
        self.assertEqual(method, "GET")
        host = urlsplit(url).netloc
        if host == "api.massive.com":
            self.assertEqual(headers["Authorization"].split()[0], "Bearer")
        else:
            self.assertEqual(host, "data.alpaca.markets")
            self.assertEqual(headers, {"APCA-API-KEY-ID": "alpaca-key", "APCA-API-SECRET-KEY": "alpaca-secret"})
        self.assertFalse(retries)
        self.assertFalse(redirect)
        self.calls.append((url, fields.copy()))
        return self.respond(url, fields)

    def upstream(self, url, fields):
        if "/v2/reference/news" in url:
            symbol = fields["ticker"]
            article = {
                "id": f"{symbol}-01", "title": f"Synthetic {symbol} headline",
                "publisher": {"name": f"Synthetic {symbol} Press"},
                "article_url": f"https://news.example/{symbol}/one",
                "published_utc": (self.now - timedelta(minutes=10)).isoformat(),
                "tickers": [symbol, "ZZZ"],
                "insights": [{"ticker": "ZZZ", "sentiment": "negative"}, {"ticker": symbol, "sentiment": "neutral"}],
            }
            duplicate = {**article, "id": f"{symbol}-duplicate", "published_utc": (self.now - timedelta(minutes=20)).isoformat()}
            unrelated = {**article, "id": "unrelated", "tickers": ["ZZZ"], "article_url": "https://news.example/unrelated"}
            return reply([unrelated, article, duplicate])
        if "/v1/indicators/" in url:
            end = date.fromisoformat(fields["timestamp.lte"])
            start = date.fromisoformat(fields["timestamp.gte"])
            sessions = self.calendar.sessions_in_range(end - timedelta(days=480), end)
            values = [{
                "timestamp": aggregate(session.date(), 100)["t"],
                "value": 63.125 if "/rsi/" in url else 100 + index - (fields["window"] - 1) / 2,
            } for index, session in enumerate(sessions) if session.date() >= start]
            return reply({"values": values[::-1]})
        expected = date.fromisoformat(urlsplit(url).path.rsplit("/", 1)[-1])
        sessions = self.calendar.sessions_in_range((expected - timedelta(days=480)).isoformat(), expected.isoformat())
        bars = [aggregate(session.date(), 100 + index) for index, session in enumerate(sessions)]
        today = self.now.astimezone(ET).date()
        later = [aggregate(today, 9999)] if today > expected else []
        return reply([*later, *bars[::-1]])

    def test_closing_report_uses_the_exchange_close_after_the_feed_delay(self) -> None:
        early_close = datetime(2026, 11, 27, 18, tzinfo=UTC)
        self.assertEqual(last_completed_equity_session(self.calendar, early_close + timedelta(minutes=19)), date(2026, 11, 25))
        self.assertEqual(last_completed_equity_session(self.calendar, early_close + timedelta(minutes=20)), date(2026, 11, 27))
        self.assertEqual(last_completed_equity_session(self.calendar, early_close + timedelta(days=1)), date(2026, 11, 27))

    def test_aapl_and_ibm_sessions_indicators_and_original_news(self) -> None:
        with TestClient(create_app(self.provider, interpret=demo_brief)) as client:
            for instrument, symbol in ((AAPL, "AAPL"), (IBM, "IBM")):
                if symbol == "IBM":
                    self.now += timedelta(minutes=1)
                with self.subTest(instrument=instrument):
                    path = f"/api/v1/instruments/{instrument}/overview"
                    value = client.get(path).json()
                    bars = value["bars"]
                    self.assertEqual(value["instrument"]["symbol"], symbol)
                    self.assertEqual(len(bars), 252)
                    self.assertEqual(bars[-1]["sessionDate"], "2026-11-25")
                    self.assertEqual(value["marketMeta"]["source"], "massive")
                    self.assertEqual(value["marketMeta"]["status"], "fresh")
                    self.assertEqual(value["marketMeta"]["through"], "2026-11-25T21:00:00Z")
                    self.assertEqual(value["indicators"][0]["sma50"], bars[0]["close"] - 24.5)
                    self.assertEqual(value["indicators"][-1]["rsi14"], 63.125)
                    self.assertAlmostEqual(value["indicators"][-1]["sma20"], bars[-1]["close"] - 9.5)
                    article, = value["news"]
                    self.assertEqual(article["publisher"], f"Synthetic {symbol} Press")
                    self.assertEqual(article["url"], f"https://news.example/{symbol}/one")
                    self.assertEqual(article["providerSentiment"], "neutral")
                    self.assertEqual(value["newsMeta"]["through"], article["publishedAt"])
                    self.assertEqual(client.get(path).json(), value)
            self.assertEqual(len(self.calls), 10)
            self.assertEqual(self.calls[0][1]["adjusted"], "true")
            self.assertEqual(self.calls[1][1]["ticker"], "AAPL")
            self.assertEqual(self.calls[6][1]["ticker"], "IBM")
            for (url, fields), (kind, window) in zip(self.calls[2:5], (("sma", 50), ("sma", 20), ("rsi", 14)), strict=True):
                self.assertIn(f"/v1/indicators/{kind}/AAPL", url)
                self.assertEqual(fields["window"], window)
                self.assertEqual(fields["timespan"], "day")
                self.assertEqual(fields["series_type"], "close")
                self.assertEqual(fields["adjusted"], "true")
                self.assertEqual(fields["timestamp.lte"], "2026-11-25")

            self.now = datetime(2026, 11, 28, 5, tzinfo=UTC)
            holiday_close = client.get(f"/api/v1/instruments/{AAPL}/overview").json()
            self.assertEqual(holiday_close["bars"][-1]["sessionDate"], "2026-11-27")
            self.assertEqual(holiday_close["marketMeta"]["through"], "2026-11-27T18:00:00Z")
            self.now = datetime(2026, 11, 30, 20, tzinfo=UTC)
            following_monday = client.get(f"/api/v1/instruments/{AAPL}/overview").json()
            self.assertEqual(following_monday["marketMeta"]["status"], "fresh")
            self.assertEqual(following_monday["bars"][-1]["sessionDate"], "2026-11-27")
            self.assertEqual(len([call for call in self.calls if "/aggs/" in call[0]]), 3)

    def test_missing_volume_preserves_price_and_restarts_the_volume_window(self) -> None:
        expected = date(2026, 11, 25)
        sessions = self.calendar.sessions_in_range(expected - timedelta(days=80), expected)[-42:]
        bars = [{**aggregate(session.date(), 100 + index), "v": 125.5} for index, session in enumerate(sessions)]
        del bars[20]["v"]
        bars[-1]["v"] = 0
        self.respond = lambda url, fields: reply(bars[::-1]) if "/aggs/" in url else self.upstream(url, fields)
        with TestClient(create_app(self.provider, interpret=demo_brief)) as client:
            overview = client.get(f"/api/v1/instruments/{AAPL}/overview").json()
            self.assertEqual(client.get(f"/api/v1/instruments/{AAPL}/overview").json(), overview)
        self.assertIsNone(overview["bars"][20]["volume"])
        self.assertEqual(overview["bars"][-1]["volume"], 0)
        indicators = overview["indicators"]
        self.assertEqual(indicators[20]["volumeAvg20"], 125.5)
        self.assertIsNone(indicators[20]["relativeVolume20"])
        self.assertEqual(indicators[20]["rsi14"], 63.125)
        self.assertIsNone(indicators[-2]["volumeAvg20"])
        self.assertEqual(indicators[-1]["volumeAvg20"], 125.5)
        self.assertEqual(indicators[-1]["relativeVolume20"], 0.0)

    def test_indicator_failures_and_imputed_dates_do_not_supply_missing_metrics(self) -> None:
        expected = date(2026, 11, 25)
        sessions = self.calendar.sessions_in_range(expected - timedelta(days=120), expected)[-73:]
        bars = [aggregate(session.date(), 100 + index) for index, session in enumerate(sessions)]
        del bars[-21]["h"]

        def upstream(url, fields):
            if "/aggs/" in url:
                return reply(bars[::-1])
            if "/sma/" in url and fields["window"] == 20:
                return HTTPResponse(status=403)
            if "/rsi/" in url:
                return reply({"values": [
                    {"timestamp": aggregate(session.date(), 100)["t"], "value": 0 if session.date() == expected else 61.25}
                    for session in sessions if session != sessions[-2]
                ]})
            return self.upstream(url, fields)

        self.respond = upstream
        with TestClient(create_app(self.provider, interpret=demo_brief)) as client:
            overview = client.get(f"/api/v1/instruments/{AAPL}/overview").json()
        self.assertEqual(overview["marketMeta"]["status"], "fresh")
        self.assertTrue(overview["news"])
        indicators = overview["indicators"]
        self.assertEqual(len(indicators), 72)
        self.assertNotIn(str(sessions[-21].date()), {row["sessionDate"] for row in indicators})
        self.assertIsNotNone(indicators[-21]["sma50"])
        self.assertIsNone(indicators[-20]["dayChangePct"])
        self.assertIsNone(indicators[-7]["rsi14"])
        self.assertEqual(indicators[-6]["rsi14"], 61.25)
        self.assertIsNone(indicators[-2]["rsi14"])
        self.assertEqual(indicators[-1]["rsi14"], 0)
        self.assertIsNone(indicators[-1]["sma20"])
        self.assertIsNone(indicators[-1]["sma50"])
        self.assertIsNotNone(indicators[-1]["atr14"])
        latest_metrics = {row["metric"] for row in overview["evidence"] if row["kind"] == "indicator"}
        self.assertEqual(latest_metrics, {"atr14", "dayChangePct", "rsi14"})

    @skipUnless(getenv("RICHMAN_AAPL_HISTORY_CSV"), "Supply the pinned public CSV documented in README.md")
    def test_public_aapl_history_matches_decimal_reference(self) -> None:
        with Path(getenv("RICHMAN_AAPL_HISTORY_CSV")).open(encoding="utf-8", newline="") as sample:
            history = list(DictReader(sample))[-301:]
        self.assertEqual(len(history), 301)
        self.assertEqual(history[0]["Date"], "2015-12-08")
        self.now = self.origin = datetime(2017, 2, 17, 12, tzinfo=UTC)
        prices = {field: [Decimal(row[f"AAPL.{field}"]) for row in history]
                  for field in ("Open", "High", "Low", "Close", "Volume")}
        dates = [date.fromisoformat(row["Date"]) for row in history]
        bars = [{
            "t": int(datetime.combine(day, time.min, ET).timestamp() * 1000),
            "o": float(prices["Open"][i]), "h": float(prices["High"][i]), "l": float(prices["Low"][i]),
            "c": float(prices["Close"][i]), "v": float(prices["Volume"][i]),
        } for i, day in enumerate(dates)]
        closes, volumes = prices["Close"], prices["Volume"]
        changes = [closes[i] - closes[i - 1] for i in range(1, len(history))]
        gains, losses = ([max(Decimal(0), change * sign) for change in changes] for sign in (1, -1))
        true_ranges = [max(prices["High"][i], closes[i - 1]) - min(prices["Low"][i], closes[i - 1])
                       for i in range(1, len(history))]
        gain, loss, atr = (sum(seq[:14]) / 14 for seq in (gains, losses, true_ranges))
        reference = []
        for i in range(15, len(history)):
            gain, loss, atr = ((13 * prior + seq[i - 1]) / 14
                               for prior, seq in ((gain, gains), (loss, losses), (atr, true_ranges)))
            if i < 49:
                continue
            avg = sum(volumes[i - 20:i]) / 20
            reference.append({
                "sessionDate": str(dates[i]), "dayChangePct": (closes[i] / closes[i - 1] - 1) * 100,
                "sma20": sum(closes[i - 19:i + 1]) / 20, "sma50": sum(closes[i - 49:i + 1]) / 50,
                "rsi14": 100 - 100 / (1 + gain / loss), "atr14": atr,
                "volumeAvg20": avg, "relativeVolume20": volumes[i] / avg,
            })

        def upstream(url, fields):
            if "/aggs/" in url:
                return reply(bars[::-1])
            if "/v1/indicators/" in url:
                metric = "rsi14" if "/rsi/" in url else f"sma{fields['window']}"
                return reply({"values": [{"timestamp": bar["t"], "value": float(row[metric])}
                                         for bar, row in zip(bars[49:], reference, strict=True)][::-1]})
            return reply([])

        self.respond = upstream
        with TestClient(create_app(self.provider, interpret=demo_brief)) as client:
            response = client.get(f"/api/v1/instruments/{AAPL}/overview")
        self.assertEqual(response.status_code, 200)
        indicators = response.json()["indicators"]
        self.assertEqual(len(indicators), 252)
        for actual, expected in zip(indicators, reference, strict=True):
            self.assertEqual(actual["sessionDate"], expected["sessionDate"])
            for metric in ("dayChangePct", "sma20", "sma50", "rsi14", "atr14", "volumeAvg20", "relativeVolume20"):
                self.assertLessEqual(abs(Decimal(str(actual[metric])) - expected[metric]), Decimal("0.00000051"),
                                     f"{actual['sessionDate']} {metric}")

    def test_pagination_and_all_feeds_share_the_same_rolling_budget(self) -> None:
        def paginated(url, fields):
            if "cursor=old" in url:
                return reply([aggregate(date(2026, 11, 24), 99)])
            if "/AAPL/" in url:
                return reply([aggregate(date(2026, 11, 25), 100)],
                             next_url="https://api.massive.com/v2/aggs/ticker/AAPL/range/1/day/2025-06-03/2026-11-25?cursor=old")
            return self.upstream(url, fields)

        self.respond = paginated
        self.assertEqual(len(self.provider.snapshot(AAPL).bars), 2)
        initial = self.provider.snapshot(IBM)
        self.assertEqual(initial.market_meta.status, "fresh")
        self.assertEqual(initial.news_meta.status, "fresh")
        self.assertEqual(initial.provider_indicators, {})
        self.assertEqual(len(self.calls), 5)
        self.now += timedelta(seconds=59)
        self.assertEqual(self.provider.snapshot(IBM).provider_indicators, {})
        self.assertEqual(len(self.calls), 5)
        self.now += timedelta(seconds=1)
        self.assertEqual(set(self.provider.snapshot(IBM).provider_indicators), {"sma20", "sma50", "rsi14"})
        self.assertEqual(len(self.calls), 8)

    def test_cached_feeds_survive_429_and_timeout_independently(self) -> None:
        initial = self.provider.snapshot(AAPL)
        self.now += timedelta(hours=1)
        self.respond = lambda url, fields: HTTPResponse(status=429, headers={"Retry-After": "90"})
        limited = self.provider.snapshot(AAPL)
        self.assertEqual(limited.news, initial.news)
        self.assertEqual(limited.news_meta.status, "stale")
        self.assertEqual(limited.news_meta.fetchedAt, initial.news_meta.fetchedAt)
        self.assertEqual(limited.market_meta.status, "fresh")
        self.now += timedelta(seconds=89)
        self.assertEqual(self.provider.snapshot(IBM).market_meta.status, "unavailable")
        self.assertEqual(len(self.calls), 6)

        def time_out(_url, _fields):
            raise ReadTimeoutError(None, None, "synthetic timeout")

        self.respond = time_out
        self.now = datetime(2026, 11, 28, 5, tzinfo=UTC)
        retry = self.provider.snapshot(AAPL)
        self.assertEqual(retry.bars, initial.bars)
        self.assertEqual(retry.provider_indicators, initial.provider_indicators)
        self.assertEqual(retry.market_meta.status, "stale")
        self.assertEqual(retry.news_meta.status, "stale")
        self.assertEqual(self.provider.snapshot(AAPL), retry)
        self.assertEqual(len(self.calls), 8)

        self.now += timedelta(days=8)
        expired = self.provider.snapshot(AAPL)
        self.assertEqual(expired.news, [])
        self.assertEqual(expired.news_meta.status, "unavailable")

    def test_empty_bar_refresh_preserves_history_until_retry(self) -> None:
        initial = self.provider.snapshot(AAPL)
        self.now = datetime(2026, 11, 27, 18, 21, tzinfo=UTC)
        self.respond = lambda url, fields: reply([]) if "/aggs/" in url else self.upstream(url, fields)
        stale = self.provider.snapshot(AAPL)
        self.assertEqual(stale.bars, initial.bars)
        self.assertEqual(stale.provider_indicators, initial.provider_indicators)
        self.assertEqual(stale.market_meta, initial.market_meta.model_copy(update={"status": "stale"}))
        self.assertEqual(stale.news_meta.status, "fresh")
        self.assertEqual(self.make_provider().snapshot(AAPL), stale)
        calls = len(self.calls)
        self.respond = self.upstream
        self.now += timedelta(seconds=59)
        self.assertEqual(self.provider.snapshot(AAPL), stale)
        self.assertEqual(len(self.calls), calls)
        self.now += timedelta(seconds=1)
        recovered = self.provider.snapshot(AAPL)
        self.assertEqual(recovered.market_meta.status, "fresh")
        self.assertEqual(recovered.bars[-1].sessionDate, date(2026, 11, 27))

    def test_empty_first_page_retries_within_same_session(self) -> None:
        self.respond = lambda url, fields: reply([aggregate(date(2026, 11, 27), 9999)])
        empty = self.provider.snapshot(AAPL, include_news=False)
        self.assertEqual((empty.bars, empty.market_meta.status), ([], "empty"))
        self.respond = self.upstream
        self.now += timedelta(seconds=59)
        self.assertEqual(self.provider.snapshot(AAPL, include_news=False), empty)
        self.assertEqual(len(self.calls), 1)
        self.now += timedelta(seconds=1)
        self.assertEqual(self.provider.snapshot(AAPL, include_news=False).market_meta.status, "fresh")

    def test_indicator_rate_limit_keeps_available_market_data(self) -> None:
        def upstream(url, fields):
            if "/sma/" in url and fields["window"] == 20:
                return HTTPResponse(status=429, headers={"Retry-After": "90"})
            return self.upstream(url, fields)

        self.respond = upstream
        with TestClient(create_app(self.provider, interpret=demo_brief)) as client:
            response = client.get(f"/api/v1/instruments/{AAPL}/overview")

        self.assertEqual(response.status_code, 200)
        overview = response.json()
        self.assertEqual(overview["marketMeta"]["status"], "fresh")
        self.assertEqual(len(overview["bars"]), 252)
        self.assertTrue(overview["news"])
        latest = overview["indicators"][-1]
        self.assertIsNotNone(latest["sma50"])
        self.assertEqual(latest["relativeVolume20"], 1)
        self.assertIsNotNone(latest["atr14"])
        self.assertIsNone(latest["sma20"])
        self.assertIsNone(latest["rsi14"])
        self.assertEqual(len(self.calls), 4)

    def test_sqlite_reuses_same_key_and_purges_data_on_access_loss(self) -> None:
        initial = self.provider.snapshot(AAPL)
        restarted = self.make_provider()
        self.assertEqual(restarted.snapshot(AAPL), initial)
        self.assertEqual(len(self.calls), 5)

        self.now += timedelta(hours=1)
        self.respond = lambda url, fields: HTTPResponse(status=401)
        revoked = restarted.snapshot(AAPL)
        self.assertEqual(revoked.bars, [])
        self.assertEqual(revoked.news, [])
        self.assertEqual(revoked.provider_indicators, {})
        self.assertEqual(revoked.market_meta.status, "unavailable")
        self.assertEqual(revoked.news_meta.status, "unavailable")

        self.respond = self.upstream
        self.now += timedelta(minutes=2)
        self.assertTrue(self.provider.snapshot(AAPL).bars)
        self.respond = lambda url, fields: HTTPResponse(status=503)
        different_key = self.make_provider(key="other-key").snapshot(AAPL)
        self.assertEqual(different_key.bars, [])
        self.assertEqual(different_key.news, [])

    def test_same_instrument_concurrent_requests_share_a_refresh(self) -> None:
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.provider.snapshot, (AAPL, AAPL)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.calls), 5)

    def alpaca_bars(self, fields, count):
        end = datetime.fromisoformat(fields["end"]).astimezone(ET).date()
        return [
            {**aggregate(day.date(), 1_000 + index), "t": day.replace(tzinfo=ET).tz_convert(UTC).isoformat()}
            for index, day in enumerate(self.calendar.sessions_window(end.isoformat(), -count))
        ]

    def test_complete_alpaca_history_only_requests_massive_news(self) -> None:
        def respond(url, fields):
            if url.startswith("https://api.massive.com/"):
                return self.upstream(url, fields)
            self.assertEqual(url, "https://data.alpaca.markets/v2/stocks/bars")
            self.assertEqual((fields["symbols"], fields["timeframe"], fields["feed"], fields["adjustment"]),
                             ("AAPL", "1Day", "sip", "split"))
            self.assertEqual(fields["end"], "2026-11-25T21:00:00+00:00")
            rows = self.alpaca_bars(fields, 301)
            if fields.get("page_token") == "older":
                return alpaca_page("AAPL", rows[:200])
            extra = {**rows[-1], "t": "2026-11-27T05:00:00Z", "c": 9_999}
            return alpaca_page("AAPL", [*rows[200:], extra], "older")

        self.respond = respond
        provider = AlpacaUsEquityProvider("alpaca-key", "alpaca-secret", self.provider, clock=lambda: self.now)
        path = f"/api/v1/instruments/{AAPL}/overview"
        with TestClient(create_app(provider, interpret=demo_brief)) as client:
            overview = client.get(path).json()
            self.assertEqual(overview["marketMeta"]["source"], "alpaca")
            self.assertEqual(overview["marketMeta"]["status"], "fresh")
            self.assertEqual(overview["newsMeta"]["source"], "massive")
            self.assertEqual(overview["news"][0]["id"], "AAPL-01")
            self.assertEqual(len(overview["bars"]), 252)
            self.assertEqual(overview["bars"][-1]["close"], 1_300)
            first = overview["indicators"][0]
            self.assertEqual(first["sma50"], 1_024.5)
            self.assertEqual(first["sma20"], 1_039.5)
            self.assertAlmostEqual(first["dayChangePct"], 100 / 1_048, places=6)
            self.assertEqual(first["rsi14"], 100)
            self.assertEqual(first["atr14"], 2)
            self.assertEqual(first["volumeAvg20"], 123_456)
            self.assertEqual(first["relativeVolume20"], 1)
            self.assertEqual(client.get(path).json(), overview)
        self.assertEqual([urlsplit(url).path for url, _ in self.calls],
                         ["/v2/stocks/bars", "/v2/stocks/bars", "/v2/reference/news"])

    def test_short_alpaca_history_falls_back_to_massive_and_preserves_partial_data(self) -> None:
        def respond(url, fields):
            if url.startswith("https://data.alpaca.markets/"):
                return alpaca_page(fields["symbols"], self.alpaca_bars(fields, 35))
            if "/aggs/ticker/IBM/" in url:
                return HTTPResponse(status=503)
            return self.upstream(url, fields)

        self.respond = respond
        provider = AlpacaUsEquityProvider("alpaca-key", "alpaca-secret", self.provider, clock=lambda: self.now)
        with TestClient(create_app(provider, interpret=demo_brief)) as client:
            aapl = client.get(f"/api/v1/instruments/{AAPL}/overview").json()
            self.assertEqual(aapl["marketMeta"]["source"], "massive")
            self.assertEqual(len(aapl["bars"]), 252)
            self.assertTrue(all(bar["close"] < 1_000 for bar in aapl["bars"]))
            self.assertEqual(aapl["indicators"][0]["sma50"], aapl["bars"][0]["close"] - 24.5)
            self.assertEqual(aapl["indicators"][0]["rsi14"], 63.125)

            self.now += timedelta(minutes=1)
            ibm = client.get(f"/api/v1/instruments/{IBM}/overview").json()
            self.assertEqual(ibm["marketMeta"]["source"], "alpaca")
            self.assertEqual(len(ibm["bars"]), 35)
            self.assertEqual(ibm["indicators"][-1]["sma20"], 1_024.5)
            self.assertIsNone(ibm["indicators"][-1]["sma50"])
            self.assertEqual(ibm["newsMeta"]["source"], "massive")
            self.assertEqual(ibm["news"][0]["id"], "IBM-01")
        self.assertTrue(any("/aggs/ticker/IBM/" in url for url, _ in self.calls))

    def test_alpaca_429_falls_back_until_account_limit_resets(self) -> None:
        reset = self.now + timedelta(seconds=90)

        def respond(url, fields):
            if url.startswith("https://data.alpaca.markets/"):
                if self.now < reset:
                    return HTTPResponse(status=429, headers={"X-RateLimit-Reset": str(int(reset.timestamp()))})
                return alpaca_page(fields["symbols"], self.alpaca_bars(fields, 301))
            return self.upstream(url, fields)

        self.respond = respond
        provider = AlpacaUsEquityProvider("alpaca-key", "alpaca-secret", self.provider, clock=lambda: self.now)
        aapl_path = f"/api/v1/instruments/{AAPL}/overview"
        with TestClient(create_app(provider, interpret=demo_brief)) as client:
            limited = client.get(aapl_path).json()
            self.assertEqual(limited["marketMeta"]["source"], "massive")
            self.assertEqual(limited["indicators"][0]["sma50"], limited["bars"][0]["close"] - 24.5)
            self.now = reset - timedelta(seconds=1)
            ibm = client.get(f"/api/v1/instruments/{IBM}/overview").json()
            self.assertEqual(ibm["marketMeta"]["source"], "massive")
            self.assertEqual(client.get(aapl_path).json(), limited)
            self.assertEqual(sum(urlsplit(url).netloc == "data.alpaca.markets" for url, _ in self.calls), 1)

            self.now = reset
            recovered = client.get(aapl_path).json()
            self.assertEqual(recovered["marketMeta"]["source"], "alpaca")
            self.assertNotEqual(recovered["snapshotId"], limited["snapshotId"])
            self.assertEqual(recovered["indicators"][0]["sma50"], 1_024.5)
            brief = client.post(aapl_path.replace("/overview", "/brief"), json={"snapshotId": limited["snapshotId"]})
            self.assertEqual(brief.status_code, 409)
            self.assertEqual(brief.json()["detail"], "snapshot_changed")
        self.assertEqual(sum("/aggs/" in url for url, _ in self.calls), 2)

    def test_alpaca_credentials_without_massive_serve_live_bars(self) -> None:
        self.respond = lambda _url, fields: alpaca_page(fields["symbols"], self.alpaca_bars(fields, 2))
        with patch.dict(environ, {}, clear=True):
            provider, _ = equity_and_news_from_env(config={}, alpaca_key_id="alpaca-key", alpaca_secret_key="alpaca-secret")
        with TestClient(create_app(provider, interpret=demo_brief)) as client:
            overview = client.get(f"/api/v1/instruments/{AAPL}/overview").json()
        self.assertEqual(overview["marketMeta"]["source"], "alpaca")
        self.assertEqual(overview["newsMeta"]["status"], "unavailable")
        self.assertEqual([bar["close"] for bar in overview["bars"]], [1_000, 1_001])
