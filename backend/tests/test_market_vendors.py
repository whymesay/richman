from datetime import UTC, datetime, timedelta
from os import environ
from pathlib import Path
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
from backend.market import HISTORY_SESSIONS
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
            "RICHMAN_RESEARCH_AUTO": "0", "RICHMAN_RESEARCH_DB": str(folder / "research.sqlite3"),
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
        environ.update(RICHMAN_CRYPTO_VENDORS="alpha_vantage,yfinance", RICHMAN_CRYPTO_SOURCES="massive", RICHMAN_NEWS_VENDORS="")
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
        with self.assertRaisesRegex(ValueError, r"^RICHMAN_NEWS_VENDORS accepts yfinance, alpha_vantage, aihot, massive$"):
            create_app_from_env(credentials=self.credentials)
