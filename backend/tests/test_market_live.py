import asyncio
import json
from base64 import b64encode
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, datetime, timedelta
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import httpx
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from yfinance.pricing_pb2 import PricingData

from backend.app import create_app_from_env
from backend.credentials import ApiCredential, CredentialStore
from backend.live import FeedUnavailable
from backend.market_live import EquityQuotes, _coinbase_snapshot, _equity_prices, _equity_timeout
from backend.tests.test_equity_directory import payload


AAPL = "/api/v1/live/instruments/XNAS:AAPL"
IBM = "/api/v1/live/instruments/XNYS:IBM"
BITCOIN = "/api/v1/live/instruments/CRYPTO:BTC-USD"
ETHER = "/api/v1/live/instruments/CRYPTO:ETH-USDT"
STAMP = 1_796_139_000_000


class Upstream:
    def __init__(self, *frames):
        self.frames = asyncio.Queue()
        for frame in frames:
            self.frames.put_nowait(frame)
        self.sent = []
        self.closed = False

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def recv(self):
        frame = await self.frames.get()
        if isinstance(frame, Exception):
            raise frame
        return json.dumps(frame)


def yahoo_quote(symbol, price, time=STAMP):
    frame = PricingData(id=symbol, price=price, time=time, change_percent=1.25)
    return {"message": b64encode(frame.SerializeToString()).decode()}


class YahooQuoteTest(TestCase):
    def test_optional_percent_and_currency_in_a_print(self):
        def read(**fields):
            tick = PricingData(id="QQQ", price=187, time=STAMP, **fields)
            raw = {"message": b64encode(tick.SerializeToString()).decode()}
            return [quote for _, quote in _equity_prices("yfinance", raw)]

        self.assertIsNone(read()[0].dayChangePct)
        self.assertIsNone(read(change_percent=float("nan"))[0].dayChangePct)
        self.assertEqual(read(currency="USD", change_percent=-1.5)[0].dayChangePct, -1.5)
        self.assertEqual(read(currency="EUR"), [])


class LiveMarketTest(TestCase):
    def setUp(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.env = self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_DB": str(database),
        }, clear=True))
        self.credentials = CredentialStore()
        self.now = datetime.fromtimestamp(STAMP / 1000, UTC)
        self.enterContext(patch("backend.app.EquityQuotes", side_effect=lambda symbols, credentials:
                                EquityQuotes(symbols, credentials, clock=lambda: self.now)))
        self.upstreams: dict[str, Upstream] = {}
        self.connections = []
        self.enterContext(patch("backend.market_live.connect", self.connect_upstream))

    @asynccontextmanager
    async def connect_upstream(self, url, **kwargs):
        host = urlsplit(url).hostname
        self.connections.append(host)
        stream = self.upstreams[host]
        try:
            yield stream
        finally:
            stream.closed = True

    def client(self):
        return TestClient(create_app_from_env(credentials=self.credentials))

    def test_equity_views_share_connection_and_receive_newer_trades(self):
        yahoo = Upstream(yahoo_quote("AAPL", 200))
        self.upstreams["streamer.finance.yahoo.com"] = yahoo
        with self.client() as client, client.websocket_connect(AAPL) as first:
            quote = first.receive_json()
            self.assertEqual((quote["source"], quote["price"], quote["dayChangePct"]), ("yfinance", 200, 1.25))
            with client.websocket_connect(IBM) as second:
                client.portal.call(yahoo.frames.put_nowait, yahoo_quote("IBM", 235))
                self.assertEqual(second.receive_json()["price"], 235)
                client.portal.call(yahoo.frames.put_nowait, yahoo_quote("AAPL", 199, STAMP - 1000))
                client.portal.call(yahoo.frames.put_nowait, yahoo_quote("AAPL", 201, STAMP + 1000))
                self.assertEqual(first.receive_json()["price"], 201)
                self.assertEqual(self.connections, ["streamer.finance.yahoo.com"])
        self.assertTrue(yahoo.closed)
        self.assertTrue({"AAPL", "IBM"}.issubset(yahoo.sent[0]["subscribe"]))

    def test_extended_stream_uses_cached_same_day_reference_without_fetching_or_reusing_post_percent(self):
        self.now = datetime(2026, 12, 1, 21, 10, tzinfo=UTC)
        self.env["RICHMAN_EQUITY_VENDORS"] = "yfinance"
        current = int(self.now.timestamp())
        # The wire percentage of 1.25 is a different metric from the 6% daily change.
        yahoo = Upstream(yahoo_quote("AAPL", 105, (current - 1) * 1000))
        self.upstreams["streamer.finance.yahoo.com"] = yahoo
        closing = current - 600
        result = {"chart": {"result": [{
            "meta": {
                "symbol": "AAPL", "currency": "USD", "exchangeTimezoneName": "America/New_York",
                "dataGranularity": "1m", "regularMarketPrice": 104, "regularMarketTime": closing,
                "previousClose": 100,
            },
            "timestamp": [closing - 60, closing], "indicators": {"quote": [{"close": [103, 103.5]}]},
        }]}}
        with (patch("backend.intraday.YfData.get_raw_json", return_value=result) as load,
              patch("backend.intraday.datetime", wraps=datetime) as chart_clock,
              self.client() as client, client.websocket_connect(AAPL) as socket):
            chart_clock.now.return_value = self.now
            first = socket.receive_json()
            self.assertEqual((first["kind"], first["session"], first["price"]), ("trade", "afterhours", 105))
            self.assertIsNone(first["dayChangePct"])
            self.assertIsNone(first["regularClose"])
            load.assert_not_called()
            client.get("/api/v1/instruments/XNAS:AAPL/intraday").raise_for_status()
            client.portal.call(yahoo.frames.put_nowait, yahoo_quote("AAPL", 106, current * 1000))
            second = socket.receive_json()
            self.assertAlmostEqual(second["dayChangePct"], 6)
            self.assertEqual((second["previousClose"], second["regularClose"]["price"]), (100, 104))
            load.assert_called_once()

    def test_dynamic_listing_subscribes_only_to_its_yahoo_symbol(self):
        yahoo = Upstream(yahoo_quote("BRK-B", 450))
        self.upstreams["streamer.finance.yahoo.com"] = yahoo
        with patch("backend.equity_directory._download", return_value=payload(datetime.now(UTC))), self.client() as client:
            listing = {"instrumentId": "XNYS:BRK.B", "name": "Berkshire Hathaway Inc. Common Stock"}
            client.post("/api/v1/instruments/directory", json=listing).raise_for_status()
            with client.websocket_connect("/api/v1/live/instruments/XNYS:BRK.B") as socket:
                self.assertEqual(socket.receive_json()["price"], 450)
                self.assertEqual(yahoo.sent[0]["subscribe"], ["BRK-B"])
        self.assertTrue(yahoo.closed)

    def test_explicit_yahoo_priority_is_respected_with_alpaca_credentials(self):
        self.env["RICHMAN_EQUITY_VENDORS"] = "yfinance,alpaca"
        self.credentials.set("alpaca", ApiCredential("fixture-id", "fixture-secret"))
        self.upstreams["streamer.finance.yahoo.com"] = Upstream(yahoo_quote("AAPL", 205))
        with self.client() as client, client.websocket_connect(AAPL) as socket:
            self.assertEqual(socket.receive_json()["source"], "yfinance")
            self.assertEqual(self.connections, ["streamer.finance.yahoo.com"])

    def test_alpaca_auth_and_iex_trades(self):
        self.credentials.set("alpaca", ApiCredential("fixture-id", "fixture-secret"))
        alpaca = Upstream(
            [{"T": "success", "msg": "connected"}],
            [{"T": "success", "msg": "authenticated"}],
            [{"T": "t", "S": "AAPL", "p": 204, "t": "2026-12-01T14:30:01.000000001Z"}],
        )
        self.upstreams["stream.data.alpaca.markets"] = alpaca
        with self.client() as client, client.websocket_connect(AAPL) as socket:
            quote = socket.receive_json()
            self.assertEqual((quote["source"], quote["price"], quote["dayChangePct"]), ("alpaca_iex", 204, None))
            self.assertIn("AAPL", alpaca.sent[1]["trades"])
            self.assertEqual(alpaca.sent[0]["action"], "auth")

    def test_equity_falls_back_to_configured_finnhub(self):
        self.env["RICHMAN_EQUITY_VENDORS"] = "alpaca,finnhub,yfinance"
        self.credentials.set("alpaca", ApiCredential("fixture-id", "fixture-secret"))
        self.credentials.set("finnhub", ApiCredential("fixture-token"))
        self.upstreams["stream.data.alpaca.markets"] = Upstream([{"T": "error", "code": 402}])
        self.upstreams["ws.finnhub.io"] = Upstream({"type": "trade", "data": [{"s": "AAPL", "p": 202, "t": STAMP}]})
        with self.client() as client, client.websocket_connect(AAPL) as socket:
            quote = socket.receive_json()
            self.assertEqual((quote["source"], quote["price"]), ("finnhub", 202))
        self.assertEqual(self.connections, ["stream.data.alpaca.markets", "ws.finnhub.io"])

    def test_usd_coinbase_pushes_successive_trades(self):
        def ticker(price, second):
            return {"type": "ticker", "product_id": "BTC-USD", "price": price, "time": f"2026-12-01T14:30:0{second}Z"}

        upstream = Upstream({"type": "subscriptions"}, ticker("92100.10", 1), ticker("92101.22", 2))
        self.upstreams["ws-feed.exchange.coinbase.com"] = upstream
        with self.client() as client, client.websocket_connect(BITCOIN) as socket:
            first, second = socket.receive_json(), socket.receive_json()
            self.assertEqual((first["source"], first["price"], second["price"]), ("coinbase", 92100.10, 92101.22))
            self.assertGreater(second["asOf"], first["asOf"])
        self.assertEqual(upstream.sent[0]["product_ids"], ["BTC-USD"])
        self.assertTrue(upstream.closed)

    def test_crypto_views_share_one_upstream_and_release_it_only_after_the_last_view(self):
        upstream = Upstream({"type": "ticker", "product_id": "BTC-USD", "time": "2026-12-01T14:30:02Z", "price": "93.01"})
        self.upstreams["ws-feed.exchange.coinbase.com"] = upstream
        with self.client() as client:
            with client.websocket_connect(BITCOIN) as first:
                snapshot = first.receive_json()
                with client.websocket_connect(BITCOIN) as second:
                    self.assertEqual(second.receive_json(), snapshot)
                    self.assertEqual(len(upstream.sent), 1)
                self.assertFalse(upstream.closed)
            self.assertTrue(upstream.closed)
        self.assertEqual(self.connections, ["ws-feed.exchange.coinbase.com"])

    def test_coinbase_ticker_limit_uses_rest_temporarily_and_returns_to_stream_without_rewinding(self):
        host = "ws-feed.exchange.coinbase.com"
        first = Upstream({"type": "error", "reason": "subscription limit reached"})
        resumed = Upstream(
            {"type": "ticker", "product_id": "BTC-USD", "time": "2026-12-01T14:30:01Z", "price": "94.13"},
            {"type": "ticker", "product_id": "BTC-USD", "time": "2026-12-01T14:30:03Z", "price": "95.02"},
        )
        self.upstreams[host] = first

        def ticker(url):
            self.assertEqual(url, "https://api.exchange.coinbase.com/products/BTC-USD/ticker")
            self.upstreams[host] = resumed
            return httpx.Response(200, request=httpx.Request("GET", url),
                                  json={"price": "93.01", "time": "2026-12-01T14:30:02.532055321Z"})

        with (patch("backend.market_live.COINBASE_RECHECK", 1), patch("backend.market_live.COINBASE_INTERVAL", 0),
              patch.object(httpx.AsyncClient, "get", new=AsyncMock(side_effect=ticker)) as fetch,
              self.client() as client, client.websocket_connect(BITCOIN) as socket):
            one, two = socket.receive_json(), socket.receive_json()
            self.assertEqual(one, {"source": "coinbase_rest", "price": 93.01,
                                   "asOf": "2026-12-01T14:30:02.532055Z", "dayChangePct": None})
            self.assertEqual((two["source"], two["price"]), ("coinbase", 95.02))
            fetch.assert_awaited_once()
            self.assertEqual(self.connections, [host, host])
        self.assertTrue(first.closed and resumed.closed)

    def test_usdt_uses_okx_then_binance_when_the_upstream_closes(self):
        okx = Upstream({"data": [{"instId": "ETH-USDT", "last": "3200.11", "ts": str(STAMP)}]}, OSError())
        binance = Upstream({"e": "24hrTicker", "s": "ETHUSDT", "c": "3201.32", "E": STAMP + 1000})
        self.upstreams.update({"ws.okx.com": okx, "data-stream.binance.vision": binance})
        with self.client() as client, client.websocket_connect(ETHER) as socket:
            quotes = [socket.receive_json(), socket.receive_json()]
            self.assertEqual([(q["source"], q["price"]) for q in quotes], [("okx", 3200.11), ("binance", 3201.32)])
        self.assertEqual(okx.sent[0]["args"], [{"channel": "tickers", "instId": "ETH-USDT"}])
        self.assertTrue(binance.closed)

    def test_unknown_demo_and_cross_origin_do_not_start_upstream(self):
        self.env["RICHMAN_DATA_MODE"] = "demo"
        with self.client() as client:
            for route, origin in ((AAPL, "http://testserver"), (BITCOIN, "http://testserver"),
                                  ("/api/v1/live/instruments/UNKNOWN", "http://testserver"), (AAPL, "https://example.org")):
                with self.subTest(route=route, origin=origin), self.assertRaises(WebSocketDisconnect) as error:
                    with client.websocket_connect(route, headers={"origin": origin}) as socket:
                        socket.receive_json()
                self.assertEqual(error.exception.code, 1008)
        self.assertFalse(self.connections)


class CryptoFallbackTest(IsolatedAsyncioTestCase):
    async def test_bad_tickers_never_substitute_the_bid_ask_or_local_time_for_an_actual_trade(self):
        row = {"time": "2026-12-01T14:30:02Z", "price": "92.00"}
        for status, data in [(429, row), (200, []), (200, row | {"product_id": "ETH-USD"}),
                             (200, {"bid": "91", "ask": "93", "time": row["time"]}),
                             (200, row | {"time": "2026-12-01"}), (200, row | {"price": "-5"})]:
            with self.subTest(status=status, data=data):
                transport = httpx.MockTransport(lambda _: httpx.Response(status, json=data))
                async with httpx.AsyncClient(transport=transport) as client:
                    with self.assertRaises(FeedUnavailable):
                        await _coinbase_snapshot("BTC-USD", client)


class EquitySilenceTest(IsolatedAsyncioTestCase):
    def test_shortened_session_and_holiday_wait_for_next_session(self):
        silence = timedelta(seconds=90)
        with patch("backend.market_live.EQUITY_QUOTE_SILENCE", silence):
            for now, next_open in ((datetime(2026, 11, 26, 15, tzinfo=UTC), datetime(2026, 11, 27, 14, 30, tzinfo=UTC)),
                                   (datetime(2026, 11, 27, 17, 59, tzinfo=UTC), datetime(2026, 11, 30, 14, 30, tzinfo=UTC)),
                                   (datetime(2026, 11, 27, 18, 1, tzinfo=UTC), datetime(2026, 11, 30, 14, 30, tzinfo=UTC))):
                with self.subTest(now=now):
                    self.assertEqual(now + timedelta(seconds=_equity_timeout(now, now)), next_open + silence)

    async def test_silent_equity_falls_back_without_switching_other_symbols(self):
        loop = asyncio.get_running_loop()
        started = loop.time()
        market_open = datetime(2026, 12, 1, 14, 31, tzinfo=UTC)

        def clock():
            return market_open + timedelta(seconds=loop.time() - started)

        aapl_trade = {"T": "t", "S": "AAPL", "p": 204, "t": market_open.isoformat()}
        ibm_trade = {"T": "t", "S": "IBM", "p": 230, "t": market_open.isoformat()}
        alpaca = Upstream([{"T": "success", "msg": "authenticated"}], [aapl_trade, ibm_trade])
        fallback_stamp = int((market_open + timedelta(seconds=1)).timestamp() * 1000)
        finnhub = Upstream({"type": "trade", "data": [{"s": "AAPL", "p": 205, "t": fallback_stamp}]})
        connections = []

        @asynccontextmanager
        async def connect(url, **kwargs):
            host = urlsplit(url).hostname
            connections.append(host)
            stream = {"stream.data.alpaca.markets": alpaca, "ws.finnhub.io": finnhub}[host]
            try:
                yield stream
            finally:
                stream.closed = True

        async def keep_ibm_active():
            while True:
                correction = {**aapl_trade, "p": 203}
                await alpaca.frames.put([{"T": "ping"}, aapl_trade, correction, {**ibm_trade, "t": clock().isoformat()}])
                await asyncio.sleep(0.02)

        credentials = CredentialStore()
        credentials.set("alpaca", ApiCredential("fixture-id", "fixture-secret"))
        credentials.set("finnhub", ApiCredential("fixture-key"))
        feed = EquityQuotes(("AAPL", "IBM"), credentials, clock=clock)
        with (patch.dict(environ, {"RICHMAN_EQUITY_VENDORS": "alpaca,finnhub"}, clear=True),
              patch("backend.market_live.connect", connect),
              patch("backend.market_live.EQUITY_QUOTE_SILENCE", timedelta(milliseconds=250))):
            async with aclosing(feed.updates("AAPL")) as aapl, aclosing(feed.updates("IBM")) as ibm, asyncio.timeout(3):
                original_aapl, original_ibm = await asyncio.gather(anext(aapl), anext(ibm))
                self.assertEqual((original_aapl.price, original_ibm.price), (204, 230))
                publisher = asyncio.create_task(keep_ibm_active())
                try:
                    async for quote in aapl:
                        if quote.source == "finnhub":
                            self.assertEqual(quote.price, 205)
                            break
                    self.assertFalse(alpaca.closed)
                    next_ibm = await anext(ibm)
                    self.assertEqual(next_ibm.source, "alpaca_iex")
                    self.assertGreater(next_ibm.asOf, original_ibm.asOf)
                    self.assertEqual(connections, ["stream.data.alpaca.markets", "ws.finnhub.io"])
                finally:
                    publisher.cancel()
                    await asyncio.gather(publisher, return_exceptions=True)
            self.assertTrue(alpaca.closed and finnhub.closed)
