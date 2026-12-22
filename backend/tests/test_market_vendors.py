from datetime import UTC, datetime, time, timedelta
from functools import partial
from os import environ
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import httpx
import pandas as pd
from exchange_calendars import get_calendar
from fastapi.testclient import TestClient
from urllib3 import HTTPResponse
from yfinance.exceptions import YFRateLimitError

from backend.app import create_app_from_env
from backend.credentials import ApiCredential, CredentialStore
from backend.market import HISTORY_SESSIONS, NEW_YORK
from backend.models import DailyBar


NOW = datetime(2026, 11, 27, 19, tzinfo=UTC)
AAPL = "XNAS:AAPL"
BTC = "CRYPTO:BTC-USD"
EXPECTED = NOW.date()
YAHOO_NEWS = {
    "uuid": "article-1", "title": "AAPL article", "publisher": "Yahoo Finance", "link": "https://news.example/apple",
    "providerPublishTime": int((NOW - timedelta(minutes=10)).timestamp()), "relatedTickers": ["AAPL"],
}
ALPHA_NEWS = {
    "title": "Alpha article", "source": "Market Press", "url": "https://news.example/alpha",
    "time_published": (NOW - timedelta(hours=1)).strftime("%Y%m%dT%H%M%S"),
}


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


class MarketVendorTest(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(environ, {
            "RICHMAN_RESEARCH_DB": str(folder / "research.sqlite3"),
            "RICHMAN_MASSIVE_CACHE": str(folder / "stocks.sqlite3"), "RICHMAN_RESEARCH_INSTRUMENTS": AAPL,
            "RICHMAN_EQUITY_VENDORS": "yfinance,alpha_vantage", "RICHMAN_NEWS_VENDORS": "yfinance,alpha_vantage",
        }, clear=True))
        self.credentials = CredentialStore()
        self.credentials.set("alpha_vantage", ApiCredential("test-alpha-key"))
        for module in ("market_vendors", "crypto", "massive_stocks", "research"):
            self.enterContext(patch(f"backend.{module}.datetime", FixedDatetime))
        self.sessions = get_calendar("XNYS").sessions_window(EXPECTED.isoformat(), -HISTORY_SESSIONS).date
        self.calls = []
        self.enterContext(patch("backend.quote_vendors.yfinance.Ticker", side_effect=self.yahoo_ticker))
        self.enterContext(patch("backend.quote_vendors.YfData.get_raw_json", side_effect=self.yahoo_search))
        self.enterContext(patch("backend.quote_vendors.httpx.get", side_effect=self.alpha))
        self.yahoo_history = self.sessions
        self.yahoo_items = [YAHOO_NEWS]
        self.alpha_prices_available = True

    def yahoo_ticker(self, symbol):
        def load(**params):
            self.calls.append(("yfinance", "prices", symbol))
            self.assertFalse(params["auto_adjust"])
            if self.yahoo_history is None:
                raise YFRateLimitError
            days = self.yahoo_history
            self.assertEqual(params["end"], (EXPECTED if symbol.endswith("-USD") else EXPECTED + timedelta(days=1)).isoformat())
            return pd.DataFrame({"Open": 300.0, "High": 302.0, "Low": 299.0, "Close": 301.0, "Volume": 200},
                                index=pd.DatetimeIndex(days))
        return SimpleNamespace(history=load)

    def yahoo_search(self, url, *, params, **_):
        self.assertEqual(url, "https://query2.finance.yahoo.com/v1/finance/search")
        self.calls.append(("yfinance", "news", params["q"]))
        return {"news": self.yahoo_items}

    def alpha(self, url, *, params, **_):
        function = params["function"]
        symbol = params.get("symbol", params.get("tickers"))
        self.calls.append(("alpha_vantage", function, symbol))
        self.assertEqual(url, "https://www.alphavantage.co/query")
        self.assertEqual(params["apikey"], "test-alpha-key")
        if function == "NEWS_SENTIMENT":
            payload = {"feed": [ALPHA_NEWS]}
        elif not self.alpha_prices_available:
            payload = {"Information": "request limited test-alpha-key"}
        elif function == "DIGITAL_CURRENCY_DAILY":
            self.assertEqual(params["market"], "USD")
            payload = {"Time Series (Digital Currency Daily)": {
                (EXPECTED - timedelta(days=offset)).isoformat(): {
                    "1a. open (USD)": "29", "2a. high (USD)": "32", "3a. low (USD)": "28", "4a. close (USD)": "30",
                    "5. volume": "50",
                } for offset in range(HISTORY_SESSIONS + 1)
            }}
        else:
            self.assertEqual(function, "TIME_SERIES_DAILY_ADJUSTED")
            self.assertEqual(params["outputsize"], "full")
            payload = {"Time Series (Daily)": {
                day.isoformat(): {
                    "1. open": "20", "2. high": "22", "3. low": "18", "4. close": "20", "5. adjusted close": "1",
                    "6. volume": "10", "8. split coefficient": "2" if day == EXPECTED else "1",
                } for day in (*self.sessions, EXPECTED + timedelta(days=3))
            }}
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

    def overview(self, client, symbol=AAPL):
        response = client.get(f"/api/v1/instruments/{symbol}/overview")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_board_loads_only_requested_prices_and_keeps_daily_history_without_a_report(self):
        environ.update(RICHMAN_DATA_MODE="live")
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            def row():
                result = client.get("/api/v1/instruments/board?assetClass=equity").raise_for_status().json()
                return next(r for r in result["rows"] if r["instrumentId"] == AAPL)

            self.assertEqual(row()["closeHistory"], [])
            self.assertEqual(self.calls, [])
            path = f"/api/v1/instruments/{AAPL}/daily"
            result = client.get(path).raise_for_status().json()
            self.assertEqual((result["sessionDate"], result["return20Pct"]), ("2026-11-27", 0))
            self.assertEqual(len(result["closeHistory"]), 21)
            self.assertEqual(row(), result)
            self.assertEqual(self.calls, [("yfinance", "prices", "AAPL")])
            self.assertIsNone(client.app.state.research.store.latest())
            client.app.state.research.now = lambda: NOW + timedelta(days=4)
            self.assertEqual(row()["status"], "stale")
            self.assertEqual(row()["sessionDate"], "2026-11-27")
            client.app.state.research.now = lambda: NOW - timedelta(days=2)
            self.assertEqual(row()["closeHistory"], [])
            self.assertEqual(client.get("/api/v1/instruments/unknown/daily").json()["detail"], "instrument_not_found")
            self.assertEqual(len(self.calls), 1)

    def test_detail_seeds_the_directory_and_a_provider_change_clears_its_temporary_prices(self):
        environ.update(RICHMAN_DATA_MODE="live")
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            self.overview(client)
            calls = list(self.calls)
            def prices():
                result = client.get("/api/v1/instruments/board?assetClass=equity").raise_for_status().json()
                return next(r["closeHistory"] for r in result["rows"] if r["instrumentId"] == AAPL)
            self.assertEqual(len(prices()), 21)
            self.credentials.set("alpha_vantage", ApiCredential("new-credential"))
            self.assertEqual(prices(), [])
            self.assertEqual(self.calls, calls)
            self.assertIsNone(client.app.state.research.store.latest())

    def test_board_prices_include_crypto_and_never_start_massive_news(self):
        environ.update(RICHMAN_DATA_MODE="live", RICHMAN_EQUITY_VENDORS="yfinance,massive",
                       RICHMAN_NEWS_VENDORS="", RICHMAN_CRYPTO_VENDORS="alpha_vantage")
        self.credentials.set("massive", ApiCredential("test-key"))
        with patch("urllib3.PoolManager.request", side_effect=AssertionError("unexpected news lookup")) as request:
            with TestClient(create_app_from_env(credentials=self.credentials)) as client:
                self.assertEqual(client.get(f"/api/v1/instruments/{AAPL}/daily").json()["source"], "yfinance")
                btc = client.get(f"/api/v1/instruments/{BTC}/daily").raise_for_status().json()
                self.assertEqual((btc["sessionDate"], btc["currency"], len(btc["closeHistory"])), ("2026-11-26", "USD", 21))
                rows = client.get("/api/v1/instruments/board?assetClass=crypto").json()["rows"]
                self.assertEqual(next(r for r in rows if r["instrumentId"] == BTC), btc)
                self.assertEqual(self.calls, [("yfinance", "prices", "AAPL"), ("alpha_vantage", "DIGITAL_CURRENCY_DAILY", "BTC")])
                request.assert_not_called()

    def test_live_profile_keeps_unavailable_markets_empty(self):
        environ.update(RICHMAN_DATA_MODE="live", RICHMAN_EQUITY_VENDORS="", RICHMAN_NEWS_VENDORS="",
                       RICHMAN_CRYPTO_VENDORS="massive")
        self.yahoo_history = None
        self.yahoo_items = []
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            for asset, source in ((AAPL, "yfinance"), ("CRYPTO:BTC-USDT", "none")):
                with self.subTest(asset=asset):
                    result = self.overview(client, asset)
                    self.assertEqual(result["marketMeta"]["source"], source)
                    self.assertEqual(result["marketMeta"]["status"], "unavailable")
                    self.assertEqual(result["bars"], [])
                    self.assertEqual(result["news"], [])
            self.assertEqual(client.get("/api/v1/demo/news/aapl-outlook").status_code, 404)

    def test_precise_yahoo_success_short_circuits_both_chains_and_research_uses_it(self):
        self.yahoo_history = [*self.sessions, EXPECTED + timedelta(days=3)]
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            value = self.overview(client)
            self.assertEqual(value["marketMeta"]["source"], "yfinance")
            self.assertEqual(value["marketMeta"]["through"], "2026-11-27T18:00:00Z")
            self.assertEqual(value["bars"][-1]["sessionDate"], EXPECTED.isoformat())
            self.assertEqual(value["indicators"][0]["sma50"], 301)
            self.assertEqual(value["news"][0]["id"], "yfinance:article-1")
            self.assertEqual(value["newsMeta"]["source"], "yfinance")
            research = client.post("/api/v1/research/run", json={"period": "close"})
            self.assertEqual(research.status_code, 201, research.text)
            settings = client.get("/api/v1/research/settings").json()
            self.assertEqual(settings["configured"], ["Yahoo Finance", "Alpha Vantage"])
            self.assertEqual(settings["credentials"], ["alpha_vantage"])
            self.assertTrue(any(item["source"] == "yfinance" and item["kind"] == "news" for item in research.json()["evidence"]))
        self.assertEqual(self.calls, [("yfinance", "prices", "AAPL"), ("yfinance", "news", "AAPL")])

    def test_complete_close_survives_restart_without_reusing_news_or_changing_snapshot(self):
        path = Path(environ["RICHMAN_RESEARCH_DB"]).with_name("行情 #1.sqlite3")
        environ["RICHMAN_EQUITY_SESSION_CACHE"] = str(path)
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            initial = self.overview(client)
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.yahoo_history = None
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            restored = self.overview(client)
        self.assertEqual(initial, restored)
        self.assertEqual(self.calls, [("yfinance", "prices", "AAPL"), ("yfinance", "news", "AAPL"),
                                      ("yfinance", "news", "AAPL")])
        with sqlite3.connect(path) as db:
            db.execute("UPDATE equity_session SET bars=zeroblob(length(bars))")
        db.close()
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            fallback = self.overview(client)
        self.assertEqual(fallback["marketMeta"]["source"], "alpha_vantage")
        self.assertEqual(fallback["bars"][-1]["close"], 20)
        self.assertNotIn(b"test-alpha-key", path.read_bytes())
        self.assertNotIn(b"XNAS:AAPL", path.read_bytes())

    def test_missing_home_for_optional_cache_keeps_live_feed_usable(self):
        environ["RICHMAN_EQUITY_SESSION_CACHE"] = "~richman-nonexistent-archivist/session.sqlite3"
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            self.assertEqual(self.overview(client)["marketMeta"]["source"], "yfinance")

    def test_partial_window_is_not_persisted_or_merged_with_fallback(self):
        path = Path(environ["RICHMAN_RESEARCH_DB"]).with_name("window.sqlite3")
        environ["RICHMAN_EQUITY_SESSION_CACHE"] = str(path)
        self.yahoo_history = self.sessions[1:]
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            self.assertEqual(self.overview(client)["marketMeta"]["source"], "alpha_vantage")
        self.yahoo_history = self.sessions
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            self.assertEqual(self.overview(client)["marketMeta"]["source"], "yfinance")
        self.assertEqual(self.calls.count(("yfinance", "prices", "AAPL")), 2)

    def test_insufficient_prices_and_out_of_window_news_use_alpha_independently(self):
        self.yahoo_history = self.sessions[:-1]
        self.yahoo_items = [{**YAHOO_NEWS, "providerPublishTime": int((NOW + timedelta(minutes=1)).timestamp())}]
        with TestClient(create_app_from_env(credentials=CredentialStore())) as client:
            client.put("/api/v1/research/settings/credentials/alpha_vantage", json={"key": "test-alpha-key"}).raise_for_status()
            value = self.overview(client)
        self.assertEqual(self.calls, [
            ("yfinance", "prices", "AAPL"), ("alpha_vantage", "TIME_SERIES_DAILY_ADJUSTED", "AAPL"),
            ("yfinance", "news", "AAPL"), ("alpha_vantage", "NEWS_SENTIMENT", "AAPL"),
        ])
        self.assertEqual(value["marketMeta"]["source"], "alpha_vantage")
        self.assertEqual([bar["close"] for bar in value["bars"][-2:]], [10, 20])
        self.assertEqual([bar["volume"] for bar in value["bars"][-2:]], [20, 10])
        self.assertEqual(value["newsMeta"]["source"], "alpha_vantage")
        self.assertEqual([item["title"] for item in value["news"]], ["Alpha article"])

    def finnhub(self, url, *, params, headers, candle_status=200, news_status=200, **_):
        self.assertEqual(headers, {"X-Finnhub-Token": "test-finnhub-key"})
        self.assertNotIn("token", params)
        self.assertEqual(params["symbol"], "AAPL")
        if url == "https://finnhub.io/api/v1/stock/candle":
            self.assertEqual(params, {
                "symbol": "AAPL", "resolution": "D",
                "from": int(datetime.combine(self.sessions[0], time.min, UTC).timestamp()),
                "to": int(datetime.combine(EXPECTED + timedelta(days=1), time.min, UTC).timestamp()) - 1,
            })
            count = len(self.sessions)
            timestamps = [int(datetime.combine(day, time.min, NEW_YORK).timestamp()) for day in self.sessions]
            timestamps[-1] = int(datetime.combine(EXPECTED, time.min, UTC).timestamp())
            payload = {"s": "ok", "t": timestamps, "o": [199] * count, "h": [202] * count,
                       "l": [198] * count, "c": [200] * count, "v": [150] * count}
            status = candle_status
        else:
            self.assertEqual(url, "https://finnhub.io/api/v1/company-news")
            self.assertEqual(params, {"symbol": "AAPL", "from": (NOW - timedelta(days=7)).date().isoformat(),
                                      "to": NOW.date().isoformat()})
            article = {"id": 42, "headline": "Finnhub article", "source": "Market Press", "url": "https://news.example/finnhub",
                       "datetime": int((NOW - timedelta(hours=1)).timestamp())}
            payload = [article, {**article, "id": 43, "datetime": article["datetime"] - 1},
                       {**article, "id": 44, "datetime": int((NOW - timedelta(days=8)).timestamp())}]
            status = news_status
        return httpx.Response(status, json=payload, request=httpx.Request("GET", url))

    def test_finnhub_settings_key_enables_both_equity_feeds(self):
        environ.update(RICHMAN_EQUITY_VENDORS="finnhub", RICHMAN_NEWS_VENDORS="finnhub")
        with patch("backend.quote_vendors.httpx.get", side_effect=self.finnhub) as upstream, \
                TestClient(create_app_from_env(credentials=CredentialStore())) as client:
            path = "/api/v1/research/settings/credentials/finnhub"
            self.assertEqual(self.overview(client)["marketMeta"]["status"], "unavailable")
            upstream.assert_not_called()
            client.put(path, json={"key": "test-finnhub-key"}).raise_for_status()
            value = self.overview(client)
            self.assertEqual(value["marketMeta"]["source"], "finnhub")
            self.assertEqual(value["bars"][-1]["sessionDate"], EXPECTED.isoformat())
            self.assertEqual(len(value["bars"]), 252)
            self.assertEqual(value["indicators"][0]["sma50"], 200)
            self.assertEqual(value["newsMeta"]["source"], "finnhub")
            self.assertEqual([(item["id"], item["publisher"]) for item in value["news"]], [("finnhub:42", "Market Press")])
            self.assertNotIn("test-finnhub-key", str(value))
            self.assertIn("Finnhub", client.get("/api/v1/research/settings").json()["configured"])
            self.assertEqual(self.overview(client, BTC)["news"], [])
            client.delete(path).raise_for_status()
            self.assertEqual(self.overview(client)["marketMeta"]["status"], "unavailable")
        self.assertEqual(upstream.call_count, 2)

    def test_finnhub_candles_and_news_fall_back_independently(self):
        environ.update(RICHMAN_EQUITY_VENDORS="finnhub,yfinance", RICHMAN_NEWS_VENDORS="finnhub,yfinance")
        self.credentials.set("finnhub", ApiCredential("test-finnhub-key"))
        for candle_status, news_status, expected in ((403, 200, ("yfinance", "finnhub")), (200, 429, ("finnhub", "yfinance"))):
            with self.subTest(candle_status=candle_status, news_status=news_status):
                upstream = partial(self.finnhub, candle_status=candle_status, news_status=news_status)
                with patch("backend.quote_vendors.httpx.get", side_effect=upstream), \
                        TestClient(create_app_from_env(credentials=self.credentials)) as client:
                    overview = self.overview(client)
                    self.assertEqual((overview["marketMeta"]["source"], overview["newsMeta"]["source"]), expected)

    def test_finnhub_latest_quote_uses_the_saved_key_even_without_candle_access(self):
        environ.update(RICHMAN_EQUITY_VENDORS="finnhub", RICHMAN_NEWS_VENDORS="")
        authorization = []

        def upstream(url, *, params, headers, **options):
            if url.endswith("/stock/candle"):
                return self.finnhub(url, params=params, headers=headers, candle_status=403, **options)
            self.assertEqual(url, "https://finnhub.io/api/v1/quote")
            self.assertEqual(params, {"symbol": "AAPL"})
            key = headers["X-Finnhub-Token"]
            authorization.append(key)
            price = 205 if key == "test-finnhub-key" else 206
            return httpx.Response(200, json={"c": price, "pc": 200, "t": int(NOW.timestamp())}, request=httpx.Request("GET", url))

        with patch("backend.quote_vendors.httpx.get", side_effect=upstream), \
                TestClient(create_app_from_env(credentials=CredentialStore())) as client:
            key_path = "/api/v1/research/settings/credentials/finnhub"
            quote_path = f"/api/v1/instruments/{AAPL}/quote"
            self.assertIsNone(client.get(quote_path).raise_for_status().json())
            client.put(key_path, json={"key": "test-finnhub-key"}).raise_for_status()
            self.assertEqual(self.overview(client)["bars"], [])
            quote = client.get(quote_path).raise_for_status().json()
            self.assertEqual((quote["source"], quote["price"], quote["asOf"]), ("finnhub", 205, "2026-11-27T19:00:00Z"))
            self.assertAlmostEqual(quote["dayChangePct"], 2.5)
            self.assertEqual(client.get(quote_path).raise_for_status().json(), quote)
            self.assertIsNone(client.get(f"/api/v1/instruments/{BTC}/quote").raise_for_status().json())
            client.put(key_path, json={"key": "replacement-finnhub-key"}).raise_for_status()
            self.assertEqual(client.get(quote_path).raise_for_status().json()["price"], 206)
            client.delete(key_path).raise_for_status()
            self.assertIsNone(client.get(quote_path).raise_for_status().json())
        self.assertEqual(authorization, ["test-finnhub-key", "replacement-finnhub-key"])

    def test_finnhub_quote_cache_expires_and_unavailable_quotes_return_null(self):
        environ.update(RICHMAN_EQUITY_VENDORS="finnhub", RICHMAN_NEWS_VENDORS="")
        self.credentials.set("finnhub", ApiCredential("test-finnhub-key"))
        url = "https://finnhub.io/api/v1/quote"
        responses = [
            httpx.Response(200, json={"c": 205, "pc": 0, "t": int(NOW.timestamp())}, request=httpx.Request("GET", url)),
            httpx.Response(200, json={"c": 0, "pc": 0, "t": 0}, request=httpx.Request("GET", url)),
            httpx.Response(429, request=httpx.Request("GET", url)),
        ]
        with (
            patch("backend.quote_vendors.monotonic", return_value=0) as clock,
            patch("backend.quote_vendors.httpx.get", side_effect=responses) as upstream,
            TestClient(create_app_from_env(credentials=self.credentials)) as client,
        ):
            path = f"/api/v1/instruments/{AAPL}/quote"
            quote = client.get(path).raise_for_status().json()
            self.assertEqual(quote["price"], 205)
            self.assertIsNone(quote["dayChangePct"])
            clock.return_value = 29
            self.assertEqual(client.get(path).raise_for_status().json(), quote)
            self.assertEqual(upstream.call_count, 1)
            clock.return_value = 30
            self.assertIsNone(client.get(path).raise_for_status().json())
            self.assertIsNone(client.get(path).raise_for_status().json())
            clock.return_value = 60
            self.assertIsNone(client.get(path).raise_for_status().json())
            self.assertEqual(upstream.call_count, 3)


    def test_three_price_vendors_follow_config_order_through_rate_limits(self):
        environ["RICHMAN_EQUITY_VENDORS"] = " alpha_vantage, yfinance,alpha_vantage,alpaca "
        self.credentials.set("alpaca", ApiCredential("test-key", "test-secret"))
        self.alpha_prices_available = False
        self.yahoo_history = None

        def alpaca(_, symbol, expected):
            self.calls.append(("alpaca", "prices", symbol))
            return [DailyBar(sessionDate=expected, open=10, high=12, low=9, close=10, volume=2)]

        with patch("backend.alpaca_stocks.AlpacaUsEquityProvider._load_bars", autospec=True, side_effect=alpaca):
            with TestClient(create_app_from_env(credentials=self.credentials)) as client:
                value = self.overview(client)
        self.assertEqual(self.calls, [
            ("alpha_vantage", "TIME_SERIES_DAILY_ADJUSTED", "AAPL"), ("yfinance", "prices", "AAPL"),
            ("alpaca", "prices", "AAPL"), ("yfinance", "news", "AAPL"),
        ])
        self.assertEqual(value["marketMeta"]["source"], "alpaca")
        self.assertEqual([bar["close"] for bar in value["bars"]], [10])
        self.assertNotIn("test-alpha-key", str(value))

    def test_explicit_news_chain_does_not_start_legacy_massive_news(self):
        environ.update(RICHMAN_EQUITY_VENDORS="", RICHMAN_NEWS_VENDORS="yfinance,massive")
        self.credentials.set("massive", ApiCredential("test-key"))

        def massive(_method, url, **_):
            self.assertIn("/v2/aggs/ticker/AAPL/", url)
            return HTTPResponse(status=200, body=b'{"status":"OK","results":[]}')

        with patch("urllib3.PoolManager.request", side_effect=massive) as request:
            with TestClient(create_app_from_env(credentials=self.credentials)) as client:
                value = self.overview(client)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(value["marketMeta"]["source"], "massive")
        self.assertEqual(value["newsMeta"]["source"], "yfinance")

    def test_crypto_uses_completed_utc_history_and_explicit_order(self):
        environ.update(RICHMAN_CRYPTO_VENDORS="alpha_vantage,yfinance", RICHMAN_NEWS_VENDORS="")
        with TestClient(create_app_from_env(credentials=self.credentials)) as client:
            value = self.overview(client, BTC)
            unavailable = self.overview(client, "CRYPTO:BTC-USDT")
        self.assertEqual(self.calls, [("alpha_vantage", "DIGITAL_CURRENCY_DAILY", "BTC")])
        self.assertEqual(value["marketMeta"]["source"], "alpha_vantage")
        self.assertEqual(value["bars"][-1]["sessionDate"], "2026-11-26")
        self.assertEqual(value["marketMeta"]["through"], "2026-11-27T00:00:00Z")
        self.assertEqual(value["indicators"][0]["sma50"], 30)
        self.assertEqual(unavailable["bars"], [])
        self.assertEqual(unavailable["marketMeta"]["status"], "unavailable")

    def test_crypto_tries_yahoo_after_alpha_fails_and_missing_credentials_are_skipped(self):
        self.alpha_prices_available = False
        self.yahoo_history = [EXPECTED - timedelta(days=offset) for offset in range(HISTORY_SESSIONS, -1, -1)]
        environ.update(RICHMAN_CRYPTO_VENDORS="alpha_vantage,yfinance", RICHMAN_NEWS_VENDORS="")
        for key_value in ("test-alpha-key", ""):
            self.credentials.set("alpha_vantage", ApiCredential(key_value) if key_value else None)
            self.calls.clear()
            with self.subTest(key=bool(key_value)), TestClient(create_app_from_env(credentials=self.credentials)) as client:
                value = self.overview(client, BTC)
                self.assertEqual(value["marketMeta"]["source"], "yfinance")
                self.assertEqual(value["bars"][-1]["sessionDate"], "2026-11-26")
                expected_calls = [("alpha_vantage", "DIGITAL_CURRENCY_DAILY", "BTC")] if key_value else []
                self.assertEqual(self.calls, [*expected_calls, ("yfinance", "prices", "BTC-USD")])

    def test_unknown_vendor_is_rejected_without_echoing_the_value(self):
        environ["RICHMAN_NEWS_VENDORS"] = "yfinance,secret-value"
        with self.assertRaisesRegex(ValueError, r"^RICHMAN_NEWS_VENDORS accepts yfinance, alpha_vantage, finnhub, aihot, massive$"):
            create_app_from_env(credentials=self.credentials)
