import json
from datetime import UTC, date, datetime, time, timedelta
from os import environ
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

import ccxt
from fastapi.testclient import TestClient
from urllib3 import HTTPResponse

from backend.app import create_app
from backend.cloud import OpenAIBrief
from backend.crypto import CryptoMarketProvider, CryptoSource
from backend.demo import demo_brief
from backend.market import daily_indicators
from backend.models import LatestQuote


TODAY = date(2026, 12, 1)
USD = "CRYPTO:BTC-USD"
USDT = "CRYPTO:ETH-USDT"


def millis(day):
    return int(datetime.combine(day, time.min, UTC).timestamp()) * 1000


def week_rows(end, *, count=365, base=100, step=1):
    for index in range(count):
        close = base + index * step
        day = end - timedelta(days=count - index)
        yield [millis(day), close - 1, close + 2, close - 2, close, 100]


def get_overview(client, instrument=USD):
    response = client.get(f"/api/v1/instruments/{instrument}/overview")
    if response.status_code != 200:
        raise AssertionError(response.text)
    return response.json()


class CryptoTest(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 3, tzinfo=UTC)

    def test_demo_exposes_four_pairs_and_keeps_closed_weekends(self):
        with patch.dict(environ, {}, clear=True), patch("backend.crypto._exchange_source") as connect:
            provider = CryptoMarketProvider.from_env()
            with TestClient(create_app(interpret=demo_brief, crypto_provider=provider)) as client:
                listing = client.get("/api/v1/instruments").json()
                pairs = {row["id"]: (row["base"], row["quote"]) for row in listing if row["assetClass"] == "crypto"}
                self.assertEqual(pairs, {
                    "CRYPTO:BTC-USD": ("BTC", "USD"), "CRYPTO:ETH-USD": ("ETH", "USD"),
                    "CRYPTO:BTC-USDT": ("BTC", "USDT"), "CRYPTO:ETH-USDT": ("ETH", "USDT"),
                })
                overview = get_overview(client, USDT)
                self.assertEqual(overview["instrument"]["timezone"], "UTC")
                self.assertEqual(overview["marketMeta"]["source"], "demo")
                self.assertEqual(overview["marketMeta"]["through"], "2026-12-01T00:00:00Z")
                self.assertEqual([bar["sessionDate"] for bar in overview["bars"][-3:]],
                                 ["2026-11-28", "2026-11-29", "2026-11-30"])
            connect.assert_not_called()

    def test_quote_endpoint_can_poll_a_live_crypto_feed(self):
        provider = CryptoMarketProvider([CryptoSource("coinbase", "Coinbase Exchange", lambda *args: [])],
                                        order=("coinbase",), clock=lambda: self.now)

        async def one_quote(_service, _instrument, *, order=()):
            yield LatestQuote(source="coinbase_rest", price=42, asOf=self.now, dayChangePct=None)

        with patch("backend.app.CryptoQuotes.updates", one_quote), \
                TestClient(create_app(interpret=demo_brief, crypto_provider=provider)) as client:
            response = client.get(f"/api/v1/instruments/{USD}/quote")
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["source"], response.json()["price"]), ("coinbase_rest", 42))

    def test_removed_source_variable_cannot_activate_a_provider(self):
        with patch.dict(environ, {"RICHMAN_CRYPTO_SOURCES": "massive"}, clear=True):
            with patch("backend.crypto.massive_client") as massive:
                snapshot = CryptoMarketProvider.from_env(massive_key="sample-only").snapshot(USD)
        self.assertEqual(snapshot.market_meta.source, "demo")
        massive.assert_not_called()

    def test_crypto_indicators_use_completed_utc_days_and_previous_volume(self):
        def load(_instrument, _start, end):
            rows = list(week_rows(end, count=301))
            rows[-1][-1] = 250
            return rows

        provider = CryptoMarketProvider([CryptoSource("coinbase", "Coinbase Exchange", load)], clock=lambda: self.now)
        with TestClient(create_app(interpret=demo_brief, crypto_provider=provider)) as client:
            overview = get_overview(client)
            self.assertEqual(get_overview(client)["snapshotId"], overview["snapshotId"])
            brief = client.post(f"/api/v1/instruments/{USD}/brief", json={"snapshotId": overview["snapshotId"]})
            self.assertEqual(brief.status_code, 200, brief.text)
        indicators = overview["indicators"]
        self.assertEqual([row["sessionDate"] for row in indicators], [bar["sessionDate"] for bar in overview["bars"]])
        self.assertEqual(len(indicators), 252)
        self.assertTrue(all(row["rsi14"] == 100 and row["atr14"] == 4 for row in indicators))
        self.assertEqual(indicators[0]["sma50"], 124.5)
        self.assertEqual(indicators[-1]["sma20"], 390.5)
        self.assertAlmostEqual(indicators[-1]["dayChangePct"], 100 / 399, places=6)
        self.assertEqual(indicators[-1]["volumeAvg20"], 100)
        self.assertEqual(indicators[-1]["relativeVolume20"], 2.5)
        evidence = {item["id"]: item for item in overview["evidence"]}
        cited = [evidence[ref] for item in brief.json()["observations"] for ref in item["evidenceIds"]]
        self.assertTrue({"relativeVolume20", "rsi14", "atr14"} <= {item.get("metric") for item in cited})
        self.assertTrue(all(item["sessionDate"] == indicators[-1]["sessionDate"] for item in cited))

    def test_crypto_date_gap_restarts_all_indicator_windows(self):
        bars = CryptoMarketProvider().snapshot(USD).bars
        history = [*bars[-102:-51], *bars[-50:]]
        indicators = daily_indicators(history, equity=False, provider_indicators=None)
        self.assertIsNotNone(indicators[50].sma50)
        after_gap = indicators[51:]
        self.assertTrue(all(value is None for key, value in after_gap[0].model_dump().items() if key != "sessionDate"))
        for field, first in (("dayChangePct", 1), ("rsi14", 14), ("atr14", 14), ("sma20", 19),
                             ("volumeAvg20", 20), ("relativeVolume20", 20), ("sma50", 49)):
            with self.subTest(field=field):
                self.assertIsNone(getattr(after_gap[first - 1], field))
                self.assertIsNotNone(getattr(after_gap[first], field))

    def test_crypto_missing_volume_only_resets_volume_history(self):
        bars = list(CryptoMarketProvider().snapshot(USD).bars[-71:])
        bars[49] = bars[49].model_copy(update={"volume": None})
        indicators = daily_indicators(bars, equity=False, provider_indicators=None)
        self.assertEqual(indicators[49].volumeAvg20, 700)
        self.assertIsNone(indicators[49].relativeVolume20)
        self.assertTrue(all(row.volumeAvg20 is None and row.relativeVolume20 is None for row in indicators[50:70]))
        self.assertEqual(indicators[70].relativeVolume20, 1)
        self.assertTrue(all(row.rsi14 is not None and row.atr14 is not None and row.sma50 is not None
                            for row in indicators[49:]))

    def test_short_history_and_utc_gaps_do_not_make_up_indicator_values(self):
        def short(_instrument, _start, end):
            rows = list(week_rows(end + timedelta(days=1), count=5))
            middle_of_day = [*rows[-2]]
            middle_of_day[0] += 3_600_000
            return [rows[0], *rows[2:], middle_of_day]

        provider = CryptoMarketProvider([CryptoSource("okx", "OKX Spot", short)], clock=lambda: self.now)
        with TestClient(create_app(interpret=demo_brief, crypto_provider=provider)) as client:
            result = get_overview(client, USDT)
            self.assertEqual(result["instrument"]["quote"], "USDT")
            self.assertEqual(result["marketMeta"]["venue"], "OKX Spot")
            self.assertEqual([bar["sessionDate"] for bar in result["bars"]], ["2026-11-29", "2026-11-30"])
            self.assertIsNone(result["indicators"][0]["dayChangePct"])
            self.assertIsNotNone(result["indicators"][-1]["dayChangePct"])
            for row in result["indicators"]:
                self.assertIsNone(row["sma20"])
                self.assertIsNone(row["sma50"])

    def test_short_history_recovers_on_the_same_utc_day(self):
        sizes = iter([2, 1, 301])

        def load(_instrument, _start, end):
            return week_rows(end, count=next(sizes))

        provider = CryptoMarketProvider([CryptoSource("coinbase", "Coinbase Exchange", load)], clock=lambda: self.now)
        with TestClient(create_app(interpret=demo_brief, crypto_provider=provider)) as client:
            short = get_overview(client)
            self.assertEqual(len(short["bars"]), 2)
            self.assertIsNone(short["indicators"][-1]["sma50"])
            self.now += timedelta(seconds=30)
            self.assertEqual(get_overview(client), short)
            self.now += timedelta(seconds=30)
            self.assertEqual(get_overview(client), short)
            self.now += timedelta(minutes=1)
            complete = get_overview(client)
            self.assertEqual(len(complete["bars"]), 252)
            self.assertEqual(complete["marketMeta"]["through"], short["marketMeta"]["through"])
            self.assertIsNotNone(complete["indicators"][0]["sma50"])
            self.now += timedelta(minutes=1)
            self.assertEqual(get_overview(client), complete)

    def test_fallback_replaces_all_rows_and_recalculates_indicators(self):
        def primary(_instrument, _start, end):
            if end == TODAY:
                return week_rows(end)
            if end == TODAY + timedelta(days=1):
                raise TimeoutError
            return week_rows(end)

        def fallback(_instrument, _start, end):
            return week_rows(end, base=2000, step=2)

        provider = CryptoMarketProvider([
            CryptoSource("coinbase", "Coinbase Exchange", fallback),
            CryptoSource("massive", "Massive aggregate", primary),
        ], clock=lambda: self.now)
        with TestClient(create_app(interpret=demo_brief, crypto_provider=provider)) as client:
            initial = get_overview(client)
            self.assertEqual(initial["marketMeta"]["source"], "massive")
            self.assertEqual(initial["marketMeta"]["venue"], "Massive aggregate")
            self.now += timedelta(days=1)
            switched = get_overview(client)
            self.assertEqual(switched["marketMeta"]["source"], "coinbase")
            self.assertEqual(switched["marketMeta"]["venue"], "Coinbase Exchange")
            self.assertEqual(switched["instrument"]["quote"], "USD")
            self.assertEqual(len(switched["bars"]), 252)
            self.assertTrue(all(bar["close"] >= 2000 for bar in switched["bars"]))
            first_close = switched["bars"][0]["close"]
            self.assertEqual(switched["indicators"][0]["sma20"], first_close - 19)
            self.assertEqual(switched["indicators"][0]["sma50"], first_close - 49)
            self.assertNotEqual(switched["snapshotId"], initial["snapshotId"])
            self.now += timedelta(days=1)
            recovered = get_overview(client)
            self.assertEqual(recovered["marketMeta"]["source"], "massive")
            self.assertTrue(all(bar["close"] < 2000 for bar in recovered["bars"]))

    def test_sdk_and_ccxt_use_the_configured_pairs_and_utc_parameters(self):
        def massive_reply(method, url, *, fields, **_options):
            self.assertEqual(method, "GET")
            self.assertEqual(urlsplit(url).netloc, "api.massive.com")
            self.assertIn("/X:BTCUSD/range/1/day/", url)
            self.assertTrue(url.endswith("/2026-11-30"))
            self.assertEqual(fields["adjusted"], "false")
            results = [dict(zip(("t", "o", "h", "l", "c", "v"), row)) for row in week_rows(TODAY, count=8)]
            return HTTPResponse(status=200, body=json.dumps({"status": "OK", "results": results[::-1]}).encode())

        captured = []
        okx_available = True

        def exchange_reply(exchange, symbol, timeframe, since, limit, params):
            captured.append((exchange.id, symbol, timeframe, since, limit, params))
            if exchange.id == "binance":
                self.assertEqual(exchange.urls["api"]["public"], "https://data-api.binance.vision/api/v3")
            if exchange.id == "okx" and not okx_available:
                raise ccxt.ExchangeNotAvailable("synthetic OKX outage")
            day = datetime.fromtimestamp(since / 1000, UTC).date()
            base = 2000 if exchange.id == "okx" else 1000
            return list(week_rows(day + timedelta(days=limit), count=limit, base=base + (day - TODAY).days * 2, step=2))

        with (
            patch.dict(environ, {"RICHMAN_CRYPTO_VENDORS": "massive,coinbase,okx,binance"}, clear=True),
            patch("urllib3.PoolManager.request", side_effect=massive_reply) as massive,
            patch.object(ccxt.coinbaseexchange, "fetch_ohlcv", autospec=True, side_effect=exchange_reply),
            patch.object(ccxt.binance, "fetch_ohlcv", autospec=True, side_effect=exchange_reply),
            patch.object(ccxt.okx, "fetch_ohlcv", autospec=True, side_effect=exchange_reply),
            patch("backend.cloud.OpenAI") as openai,
        ):
            provider = CryptoMarketProvider.from_env(massive_key="sample-only")
            with patch.object(provider, "_clock", new=lambda: self.now):
                with TestClient(create_app(interpret=OpenAIBrief("local-only", "test"), crypto_provider=provider)) as client:
                    usd = get_overview(client)
                    usdt = get_overview(client, USDT)
                    brief = client.post(f"/api/v1/instruments/{USD}/brief", json={"snapshotId": usd["snapshotId"]})
                    self.assertEqual(brief.status_code, 200)
                    self.assertEqual(brief.json()["observations"], [])
                    okx_available = False
                    self.now += timedelta(days=1)
                    fallback = get_overview(client, USDT)
            openai.assert_not_called()
            massive.assert_called_once()

        self.assertEqual(usd["marketMeta"]["source"], "coinbase")
        self.assertEqual(usdt["marketMeta"]["source"], "okx")
        self.assertEqual(usdt["marketMeta"]["venue"], "OKX Spot")
        self.assertEqual(fallback["marketMeta"]["source"], "binance")
        self.assertEqual([row[0] for row in captured], ["coinbaseexchange", "coinbaseexchange", "okx", "okx", "okx", "binance"])
        self.assertTrue(all(row[1:3] == ("BTC/USD", "1d") for row in captured[:2]))
        self.assertTrue(all(row[1:3] == ("ETH/USDT", "1d") for row in captured[2:]))
        self.assertEqual(captured[2][-1]["bar"], "1Dutc")
        self.assertEqual(captured[2][-1]["until"] + 1, captured[3][3])
        self.assertEqual(captured[3][-1]["until"] + 1, millis(TODAY))
        self.assertEqual(captured[5][-1]["timeZone"], "0")
