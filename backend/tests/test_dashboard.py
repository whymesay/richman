from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app, create_app_from_env
from backend.credentials import ApiCredential, CredentialStore
from backend.crypto import CryptoMarketProvider
from backend.demo import DemoUsEquityProvider
from backend.exchange_rates import ExchangeRates, FxPoint
from backend.market import DISPLAY_SESSIONS
from backend.research_store import ResearchStore
from backend.tests.test_research_terminal import timing_snapshot


ROOT = "/api/v1/research"
SETTINGS = f"{ROOT}/settings"
QQQ = "XNAS:QQQ"
BTC = "CRYPTO:BTC-USD"
NOW = datetime(2026, 12, 2, 22, tzinfo=UTC)


class DashboardApiTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "demo",
            "RICHMAN_RESEARCH_INSTRUMENTS": f"{QQQ},{BTC}",
        }, clear=True))
        path = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        app = create_app(DemoUsEquityProvider(), crypto_provider=CryptoMarketProvider(), research_store=ResearchStore(path))
        self.engine = app.state.research
        self.now = NOW
        self.engine.now = lambda: self.now
        self.client = self.enterContext(TestClient(app))

    def test_session_tracks_short_days_holidays_weekends_and_daylight_saving(self):
        for instant, is_open, next_open in (
            ("2026-11-26T15:00", False, "2026-11-27T14:30:00Z"),
            ("2026-11-27T14:30", True, "2026-11-30T14:30:00Z"),
            ("2026-11-27T17:59", True, "2026-11-30T14:30:00Z"),
            ("2026-11-27T18:00", False, "2026-11-30T14:30:00Z"),
            ("2026-03-07T23:10", False, "2026-03-09T13:30:00Z"),
            ("2026-12-31T22:00", False, "2027-01-04T14:30:00Z"),
        ):
            with self.subTest(instant=instant):
                self.now = datetime.fromisoformat(instant).replace(tzinfo=UTC)
                row = self.client.get(f"{ROOT}/session").raise_for_status().json()
                self.assertEqual((row["isOpen"], row["nextOpen"]), (is_open, next_open))
                if instant.startswith("2026-11"):
                    self.assertEqual(row["closesAt"], "2026-11-27T18:00:00Z")
                    self.assertEqual(row["previousSessionClose"], "2026-11-25T21:00:00Z")
                    self.assertEqual(row["lastClose"], "2026-11-25T21:00:00Z" if instant < "2026-11-27T18:00"
                                     else "2026-11-27T18:00:00Z")
                self.assertLessEqual(datetime.fromisoformat(row["lastClose"]), self.now)
                self.assertLess(row["previousSessionClose"], row["opensAt"])
                self.assertLessEqual(row["previousSessionClose"], row["lastClose"])

    def test_clock_distinguishes_an_exchange_session_from_availability_of_live_charts(self):
        demo = self.client.get(f"{ROOT}/session").raise_for_status().json()
        with patch("backend.research_api.demo_data_enabled", return_value=False):
            live = self.client.get(f"{ROOT}/session").raise_for_status().json()
        self.assertEqual(demo["dataMode"], "demo")
        self.assertEqual(live, {**demo, "dataMode": "live"})

    def test_next_change_covers_extended_hours_holidays_early_close_and_dst(self):
        for instant, extended, next_change in (
            ("2026-12-03T08:59:59", None, "2026-12-03T09:00:00Z"),
            ("2026-12-03T09:00:00", "premarket", "2026-12-03T14:30:00Z"),
            ("2026-12-03T14:30:00", None, "2026-12-03T21:00:00Z"),
            ("2026-12-03T21:00:00", "afterhours", "2026-12-04T01:00:00Z"),
            ("2026-12-04T01:00:00", None, "2026-12-04T09:00:00Z"),
            ("2026-11-27T17:59:59", None, "2026-11-27T18:00:00Z"),
            ("2026-11-27T18:00:00", "afterhours", "2026-11-28T01:00:00Z"),
            ("2026-11-28T01:00:00", None, "2026-11-30T09:00:00Z"),
            ("2026-03-07T23:10:00", None, "2026-03-09T08:00:00Z"),
            ("2026-12-31T22:00:00", "afterhours", "2027-01-01T01:00:00Z"),
            ("2027-01-01T02:00:00", None, "2027-01-04T09:00:00Z"),
        ):
            with self.subTest(instant=instant):
                self.now = datetime.fromisoformat(instant).replace(tzinfo=UTC)
                data = self.client.get(f"{ROOT}/session").raise_for_status().json()
                self.assertEqual((data["extended"], data["nextChangeAt"]), (extended, next_change))

    def test_dashboard_follows_the_exchange_not_the_publication_order(self):
        reports = {}
        for period in ("intraday", "close", "premarket", "weekly"):
            reports[period] = self.client.post(f"{ROOT}/run", json={"period": period}).raise_for_status().json()["id"]
            self.now += timedelta(seconds=1)
        # The offline fixture retains its latest report and the regular archive query keeps its meaning.
        self.assertEqual(self.client.get(f"{ROOT}/overview?period=auto").json()["id"], reports["weekly"])
        self.engine.overview = Mock(side_effect=AssertionError("Reading market time must not run research"))
        with patch("backend.research_api.demo_data_enabled", return_value=False):
            for instant, phase in (
                ("2026-12-03T08:59", "close"), ("2026-12-03T09:00", "premarket"),
                ("2026-12-03T14:29", "premarket"), ("2026-12-03T14:30", "intraday"),
                ("2026-12-03T21:00", "close"), ("2026-12-05T14:30", "close"),
                ("2026-12-24T17:59", "intraday"), ("2026-12-24T18:00", "close"),
                ("2026-12-25T13:00", "close"), ("2027-03-15T08:00", "premarket"),
                ("2027-03-15T13:30", "intraday"),
            ):
                with self.subTest(instant=instant):
                    self.now = datetime.fromisoformat(instant).replace(tzinfo=UTC)
                    session = self.client.get(f"{ROOT}/session").raise_for_status().json()
                    self.assertEqual(session["phase"], phase)
                    after = instant in ("2026-12-03T21:00", "2026-12-24T18:00")
                    self.assertEqual(session["extended"], "afterhours" if after else "premarket" if phase == "premarket" else None)
                    report = self.client.get(f"{ROOT}/overview?period=auto").raise_for_status().json()
                    status = self.client.get(f"{ROOT}/status?period=auto").raise_for_status().json()
                    self.assertEqual((report["id"], status["reportId"]), (reports[phase], reports[phase]))
            self.assertEqual(self.client.get(f"{ROOT}/overview").json()["id"], reports["weekly"])
            self.assertEqual(self.client.get(f"{ROOT}/status?period=premarket").json()["reportId"], reports["premarket"])
        self.assertEqual(self.client.post(f"{ROOT}/run", json={"period": "auto"}).status_code, 422)

    def test_dashboard_does_not_substitute_another_report_when_the_current_session_is_absent(self):
        self.client.post(f"{ROOT}/run", json={"period": "intraday"}).raise_for_status()
        with patch("backend.research_api.demo_data_enabled", return_value=False):
            self.assertIsNone(self.client.get(f"{ROOT}/overview?period=auto").raise_for_status().json())
            self.assertIsNone(self.client.get(f"{ROOT}/status?period=auto").raise_for_status().json()["reportId"])

    def test_market_board_covers_the_catalog_using_only_local_samples(self):
        self.engine.overview = Mock(side_effect=AssertionError("A market page must not load news"))
        for market, tracked in (("equity", QQQ), ("crypto", BTC)):
            result = self.client.get("/api/v1/instruments/board", params={"assetClass": market}).raise_for_status().json()
            self.assertEqual((result["assetClass"], result["dataMode"], result["watched"]), (market, "demo", [tracked]))
            expected = [item.id for item in self.engine.instruments.values() if item.assetClass == market]
            self.assertEqual([row["instrumentId"] for row in result["rows"]], expected)
            for row in result["rows"]:
                self.assertEqual((row["source"], len(row["closeHistory"])), ("demo", 21))
                self.assertIsNotNone(row["return1Pct"])
                self.assertIsNotNone(row["return20Pct"])
        self.assertIsNone(self.engine.store.latest())
        self.assertEqual(self.client.get("/api/v1/instruments/board?assetClass=invalid").status_code, 422)

    def test_market_board_reuses_last_available_archive_without_live_collection_or_sample_fallback(self):
        stamp = datetime(2026, 12, 2, 21, tzinfo=UTC)
        snapshot = timing_snapshot(self.engine.instruments[QQQ], "yfinance", stamp,
                                   [(date(2026, 12, 1), 100), (date(2026, 12, 2), 105)])
        self.engine.overview = lambda instrument: snapshot
        self.engine.assets = [QQQ]
        self.client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
        self.engine.overview = Mock(side_effect=AssertionError("A market page must not request live snapshots"))
        self.engine.assets = ["XNAS:AAPL"]
        with patch("backend.app.demo_data_enabled", return_value=False):
            result = self.client.get("/api/v1/instruments/board?assetClass=equity").raise_for_status().json()
        self.assertEqual(result["dataMode"], "live")
        self.assertEqual(result["watched"], self.engine.assets)
        rows = {row["instrumentId"]: row for row in result["rows"]}
        self.assertEqual(rows[QQQ]["return1Pct"], 5)
        self.assertEqual(rows[QQQ]["source"], "yfinance")
        self.assertEqual(rows["XNAS:AAPL"]["closeHistory"], [])
        self.assertFalse(any(row["source"] == "demo" for row in result["rows"]))
        self.assertEqual(len(self.engine.store.history(5)), 1)

    def test_chart_matches_each_archived_instrument_and_never_calls_the_provider(self):
        report_id = self.client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()["id"]
        self.engine.overview = Mock(side_effect=AssertionError("Archive made a live request"))
        frozen = self.engine.store.snapshots(report_id)
        for instrument in (QQQ, BTC):
            with self.subTest(instrument=instrument):
                path = f"{ROOT}/chart/{instrument}"
                response = self.client.get(path, params={"reportId": report_id}).raise_for_status().json()
                expected = frozen[instrument]
                self.assertEqual(response["instrumentId"], instrument)
                self.assertEqual(response["snapshotId"], expected.snapshotId)
                self.assertEqual(response["reportId"], report_id)
                self.assertEqual(response["source"], "demo")
                self.assertEqual(len(response["bars"]), DISPLAY_SESSIONS)
                self.assertEqual(response["bars"], [bar.model_dump(mode="json") for bar in expected.bars])
        for instrument, report, reason in (
            ("XNAS:AAPL", report_id, "report_instrument_not_found"), (QQQ, "unknown", "report_not_found"),
        ):
            error = self.client.get(f"{ROOT}/chart/{instrument}", params={"reportId": report})
            self.assertEqual((error.status_code, error.json()), (404, {"detail": reason}))

    def test_chart_respects_report_cutoff_and_stops_at_a_missing_session(self):
        self.now = datetime(2026, 11, 30, 16, tzinfo=UTC)
        prices = [(date(2026, 11, day), 100 + day) for day in (23, 25, 27, 30)]
        snapshot = timing_snapshot(self.engine.instruments[QQQ], "yfinance", self.now.replace(hour=21), prices)
        self.engine.overview = lambda instrument: snapshot
        self.engine.assets = [QQQ]
        report_id = self.client.post(f"{ROOT}/run", json={"period": "intraday"}).raise_for_status().json()["id"]
        self.now = NOW
        chart = self.client.get(f"{ROOT}/chart/{QQQ}", params={"reportId": report_id}).raise_for_status().json()
        self.assertEqual([bar["sessionDate"] for bar in chart["bars"]], ["2026-11-25", "2026-11-27"])

    def test_demo_rates_are_local_identified_and_disallow_unknown_pairs(self):
        with patch("backend.exchange_rates.httpx.get", side_effect=AssertionError("Unexpected live FX call")):
            for currency in ("CNY", "HKD", "JPY", "EUR", "GBP"):
                row = self.client.get(f"{ROOT}/fx", params={"quote": currency}).raise_for_status().json()
                self.assertEqual((row["source"], row["base"], row["quote"]), ("demo", "USD", currency))
                self.assertGreater(len(row["points"]), 10)
                self.assertTrue(all(point["rate"] > 0 for point in row["points"]))
                self.assertEqual(row, self.client.get(f"{ROOT}/fx", params={"quote": currency}).json())
            self.assertEqual(self.client.get(f"{ROOT}/fx?quote=USDT").status_code, 422)
        settings = self.client.get(SETTINGS).json()
        self.assertEqual(settings["feedChoices"], {})
        self.assertEqual(settings["feedRoutes"]["fx"], ["demo"])
        result = self.client.put(f"{SETTINGS}/feeds/fx", json={"vendors": ["frankfurter"], "previous": None})
        self.assertEqual((result.status_code, result.json()), (409, {"detail": "feed_order_locked"}))


class FxReferenceTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(environ, {"RICHMAN_DATA_MODE": "live"}, clear=True))
        self.credentials = CredentialStore()
        self.credentials.set("alpha_vantage", ApiCredential("fixture-private-key"))
        self.now = NOW
        self.fx = ExchangeRates(self.credentials, lambda: self.now, offline=False)
        self.row = {"date": "2026-12-02", "base": "USD", "quote": "CNY", "rate": 7.1}
        self.public = "https://api.frankfurter.dev/v2/rates"

    def test_default_uses_only_public_data_filters_invalid_rows_and_coalesces_requests(self):
        rows = [
            self.row, self.row, {**self.row, "date": "2026-12-01", "rate": 7.08},
            {**self.row, "date": "2026-12-03"}, {**self.row, "date": "2026-10-01"},
            {**self.row, "quote": "JPY"}, {**self.row, "base": "GBP"},
            {**self.row, "rate": False}, {**self.row, "rate": -1}, {**self.row, "rate": 0},
            {"date": "bad"}, None, "invalid",
        ]
        response = httpx.Response(200, json=rows, request=httpx.Request("GET", self.public))
        with patch("backend.exchange_rates.httpx.get", return_value=response) as get:
            with ThreadPoolExecutor(max_workers=5) as workers:
                results = list(workers.map(self.fx.reference, ["CNY"] * 12))
            get.assert_called_once()
            self.assertEqual(get.call_args.args, (self.public,))
            self.assertEqual(get.call_args.kwargs["params"], {
                "base": "USD", "quotes": "CNY", "from": "2026-11-02", "to": "2026-12-02",
            })
            self.assertFalse(get.call_args.kwargs["follow_redirects"])
            self.assertEqual(self.fx.order, ("frankfurter",))
            self.assertTrue(all(row.source == "frankfurter" and row.status == "fresh" for row in results))
            self.assertEqual([x.rate for x in results[0].points], [7.08, 7.1])
            self.assertNotIn("fixture-private-key", results[0].model_dump_json())
            self.assertEqual(self.fx.reference("JPY").status, "fresh")
            self.assertEqual(get.call_count, 2)

    def test_conflicts_are_rejected_and_missing_public_data_does_not_spend_optional_quota(self):
        response = httpx.Response(200, json=[self.row, {**self.row, "rate": 7.2}],
                                  request=httpx.Request("GET", self.public))
        with patch("backend.exchange_rates.httpx.get", return_value=response) as get:
            result = self.fx.reference("CNY")
            self.assertEqual((result.status, result.points, result.fetchedAt), ("unavailable", [], None))
            self.assertEqual(self.fx.reference("CNY").source, "none")
            get.assert_called_once()

    def test_overlapping_books_read_only_uncached_pairs_once_regardless_of_order(self):
        rows = [self.row, {**self.row, "quote": "EUR", "rate": 0.92}, {**self.row, "quote": "JPY", "rate": 150},
                {**self.row, "quote": ["JPY"]}, {**self.row, "base": "CNY", "quote": "EUR"}]
        response = httpx.Response(200, json=rows, request=httpx.Request("GET", self.public))
        with patch("backend.exchange_rates.httpx.get", return_value=response) as get:
            pairs = [("CNY", "EUR", "CNY"), ("EUR", "CNY")] * 6
            with ThreadPoolExecutor(max_workers=4) as workers:
                results = list(workers.map(self.fx.references, pairs))
            self.assertEqual(get.call_count, 1)
            self.assertEqual(get.call_args.kwargs["params"]["quotes"], "CNY,EUR")
            for result, request in zip(results, pairs, strict=True):
                self.assertEqual(list(result), list(dict.fromkeys(request)))
                self.assertEqual(result["EUR"].points[-1].rate, 0.92)
                self.assertEqual(result["CNY"].points[-1].rate, 7.1)
            self.assertEqual(self.fx.references(("JPY", "CNY"))["JPY"].points[-1].rate, 150)
            self.assertEqual(get.call_args.kwargs["params"]["quotes"], "JPY")
            self.assertEqual(self.fx.reference("EUR").status, "fresh")
            self.assertEqual(get.call_count, 2)

    def test_batch_isolates_conflicting_pairs_and_charges_optional_quota_only_for_the_gap(self):
        fx = ExchangeRates(self.credentials, lambda: self.now, offline=False, order=("frankfurter", "alpha_vantage"))
        rows = [self.row, {**self.row, "rate": 7.2}, {**self.row, "quote": "HKD", "rate": 7.7}, self.row]
        response = httpx.Response(200, json=rows, request=httpx.Request("GET", self.public))
        with patch("backend.exchange_rates.httpx.get", return_value=response) as get, \
                patch("backend.exchange_rates.AlphaVantage.usd_rate", return_value=(NOW, 7.17)) as backup:
            data = fx.references(("HKD", "CNY"))
            get.assert_called_once()
            backup.assert_called_once_with("CNY")
            self.assertEqual((data["HKD"].source, data["HKD"].points[-1].rate), ("frankfurter", 7.7))
            self.assertEqual((data["CNY"].source, data["CNY"].points[-1].rate), ("alpha_vantage", 7.17))

    def test_custom_primary_is_honored_and_the_public_batch_contains_only_missing_pairs(self):
        fx = ExchangeRates(self.credentials, lambda: self.now, offline=False, order=("alpha_vantage", "frankfurter"))
        rows = [self.row, {**self.row, "quote": "EUR", "rate": 0.9}, {**self.row, "quote": "JPY", "rate": 155}]
        response = httpx.Response(200, json=rows, request=httpx.Request("GET", self.public))
        with patch("backend.exchange_rates.AlphaVantage.usd_rate", side_effect=[(NOW, 7), OSError(), OSError()]), \
                patch("backend.exchange_rates.httpx.get", return_value=response) as get:
            data = fx.references(("CNY", "EUR", "JPY"))
            self.assertEqual(get.call_args.kwargs["params"]["quotes"], "EUR,JPY")
            self.assertEqual([r.points[-1].rate for r in data.values()], [7, 0.9, 155])
            self.assertEqual(data["CNY"].source, "alpha_vantage")
            get.assert_called_once()

    def test_temporary_failure_keeps_only_a_bounded_stale_reference(self):
        point = FxPoint(day=NOW.date(), rate=7.1)
        with patch("backend.exchange_rates._frankfurter", side_effect=[{"CNY": [point]}, OSError(), OSError()]) as get:
            self.assertEqual(self.fx.reference("CNY").status, "fresh")
            self.now += timedelta(hours=1)
            stale = self.fx.reference("CNY")
            self.assertEqual((stale.status, stale.fetchedAt, stale.points), ("stale", NOW, [point]))
            self.now += timedelta(days=8)
            missing = self.fx.reference("CNY")
            self.assertEqual((missing.status, missing.source, missing.points), ("unavailable", "none", []))
            self.assertEqual(get.call_count, 3)

    def test_rate_expires_at_the_utc_day_boundary_even_when_cached_a_minute_ago(self):
        self.now = NOW.replace(hour=23, minute=59)
        point = FxPoint(day=NOW.date() - timedelta(days=4), rate=7.1)
        with patch("backend.exchange_rates._frankfurter", side_effect=[{"CNY": [point]}, OSError(), OSError(), OSError()]) as read:
            self.assertEqual(self.fx.reference("CNY").status, "fresh")
            self.now += timedelta(minutes=1)
            self.assertEqual(self.fx.reference("CNY").status, "stale")
            self.now += timedelta(days=3) - timedelta(minutes=1)
            self.assertEqual(self.fx.reference("CNY").status, "stale")
            self.now += timedelta(minutes=1)
            self.assertEqual(self.fx.reference("CNY").status, "unavailable")
            self.assertEqual(read.call_count, 4)

    def test_optional_feed_is_used_only_when_needed_and_checks_identity(self):
        alpha = "https://www.alphavantage.co/query"
        row = {"1. From_Currency Code": "USD", "3. To_Currency Code": "CNY", "5. Exchange Rate": "7.12",
               "6. Last Refreshed": "2026-12-02 20:00:00", "7. Time Zone": "UTC"}
        for edit, status in (({}, "fresh"), ({"5. Exchange Rate": "nan"}, "unavailable"),
                             ({"3. To_Currency Code": "HKD"}, "unavailable"),
                             ({"6. Last Refreshed": "2026-12-02 23:00:00"}, "unavailable"),
                             ({"7. Time Zone": "EST"}, "unavailable")):
            fx = ExchangeRates(self.credentials, lambda: self.now, offline=False, order=("frankfurter", "alpha_vantage"))
            response = httpx.Response(200, json={"Realtime Currency Exchange Rate": {**row, **edit}},
                                      request=httpx.Request("GET", alpha))
            with self.subTest(edit=edit), patch("backend.exchange_rates.httpx.get", side_effect=[OSError(), response]) as get:
                result = fx.reference("CNY")
                self.assertEqual(result.status, status)
                self.assertEqual([call.args[0] for call in get.call_args_list], [self.public, alpha])
                self.assertEqual(get.call_args.kwargs["params"]["function"], "CURRENCY_EXCHANGE_RATE")
                self.assertNotIn("fixture-private-key", result.model_dump_json())
                if status == "fresh":
                    self.assertEqual((result.source, result.points[0].rate), ("alpha_vantage", 7.12))
        with patch("backend.exchange_rates._frankfurter", return_value={"CNY": [FxPoint(day=NOW.date(), rate=7)]}), \
                patch("backend.exchange_rates.AlphaVantage.usd_rate", side_effect=AssertionError("Unexpected paid call")):
            fx = ExchangeRates(self.credentials, lambda: self.now, offline=False, order=("frankfurter", "alpha_vantage"))
            self.assertEqual(fx.reference("CNY").source, "frankfurter")


class FeedPreferencesTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_DB": str(self.path),
            "RICHMAN_PREDICTION_VENDORS": "skewtape",
        }, clear=True))
        self.credentials = CredentialStore()

    def client(self):
        app = create_app_from_env(credentials=self.credentials)
        app.state.research.now = lambda: NOW
        return TestClient(app)

    def test_edit_and_restart_preserve_order_and_keep_crypto_quotes_separate(self):
        usd, usdt = f"{SETTINGS}/feeds/cryptoUsd", f"{SETTINGS}/feeds/cryptoUsdt"
        with self.client() as client:
            original = client.get(SETTINGS).raise_for_status().json()
            self.assertEqual(original["feedRoutes"]["equity"], ["yfinance", "alpaca", "massive"])
            self.assertEqual(original["feedRoutes"]["cryptoUsd"], ["coinbase", "yfinance", "massive"])
            self.assertEqual(original["feedRoutes"]["news"][0], "yfinance")
            self.assertEqual(original["feedRoutes"]["fx"], ["frankfurter"])
            self.assertEqual(original["feedOverrides"], [])
            self.assertEqual(client.put(usd, json={"vendors": ["coinbase"], "previous": None}).status_code, 204)
            stale = client.put(usd, json={"vendors": ["yfinance"], "previous": None})
            self.assertEqual((stale.status_code, stale.json()), (409, {"detail": "feed_order_changed"}))
            self.assertEqual(client.put(usdt, json={"vendors": ["binance", "okx"], "previous": None}).status_code, 204)
        with self.client() as restarted:
            current = restarted.get(SETTINGS).raise_for_status().json()
            self.assertEqual(current["feedRoutes"]["cryptoUsd"], ["coinbase"])
            self.assertEqual(current["feedRoutes"]["cryptoUsdt"], ["binance", "okx"])
            self.assertCountEqual(current["feedOverrides"], ["cryptoUsd", "cryptoUsdt"])
            self.assertEqual(restarted.put(usd, json={"vendors": None, "previous": ["coinbase"]}).status_code, 204)
            routes = restarted.get(SETTINGS).json()["feedRoutes"]
            self.assertEqual(routes["cryptoUsd"], original["feedRoutes"]["cryptoUsd"])
            self.assertEqual(routes["cryptoUsdt"], ["binance", "okx"])

    def test_retired_crypto_source_cannot_lock_or_replace_saved_order(self):
        with patch.dict(environ, {"RICHMAN_CRYPTO_SOURCES": "massive"}), self.client() as client:
            settings = client.get(SETTINGS).json()
            self.assertIn("cryptoUsd", settings["feedChoices"])
            self.assertIn("cryptoUsdt", settings["feedChoices"])
            self.assertEqual(settings["feedRoutes"]["cryptoUsd"][0], "coinbase")
            client.put(f"{SETTINGS}/feeds/cryptoUsd", json={"vendors": ["yfinance"], "previous": None}).raise_for_status()
            self.assertEqual(client.get(SETTINGS).json()["feedRoutes"]["cryptoUsd"], ["yfinance"])

    def test_explicit_deployment_rules_win_and_local_order_reappears_when_unlocked(self):
        feed = f"{SETTINGS}/feeds/equity"
        with self.client() as client:
            self.assertEqual(client.put(feed, json={"vendors": ["yfinance"], "previous": None}).status_code, 204)
        with patch.dict(environ, {"RICHMAN_EQUITY_VENDORS": "massive,alpaca", "RICHMAN_CRYPTO_VENDORS": "coinbase"}), \
                self.client() as client:
            settings = client.get(SETTINGS).json()
            self.assertNotIn("equity", settings["feedChoices"])
            self.assertNotIn("cryptoUsd", settings["feedChoices"])
            self.assertEqual(settings["feedRoutes"]["equity"], ["massive", "alpaca"])
            self.assertEqual(settings["feedRoutes"]["cryptoUsd"], ["coinbase"])
            self.assertEqual(settings["feedRoutes"]["cryptoUsdt"], [])
            blocked = client.put(feed, json={"vendors": ["alpaca"], "previous": ["yfinance"]})
            self.assertEqual((blocked.status_code, blocked.json()), (409, {"detail": "feed_order_locked"}))
        with self.client() as client:
            self.assertEqual(client.get(SETTINGS).json()["feedRoutes"]["equity"], ["yfinance"])

    def test_orders_must_be_unique_nonempty_and_allowed_for_that_market(self):
        with self.client() as client:
            for name, vendors in (("equity", ["coinbase"]), ("news", []), ("fx", ["frankfurter", "frankfurter"]),
                                  ("cryptoUsdt", ["yfinance"]), ("cryptoUsd", ["binance"]), ("fx", ["demo"])):
                with self.subTest(name=name, vendors=vendors):
                    result = client.put(f"{SETTINGS}/feeds/{name}", json={"vendors": vendors, "previous": None})
                    self.assertEqual((result.status_code, result.json()), (422, {"detail": "invalid_feed_order"}))
            self.assertEqual(client.get(SETTINGS).json()["feedOverrides"], [])

    def test_new_quotes_and_news_use_saved_preferences_without_a_restart(self):
        self.credentials.set("alpha_vantage", ApiCredential("synthetic-key"))
        self.enterContext(patch("backend.market_vendors.yahoo_prices", return_value=[]))
        self.enterContext(patch("backend.market_vendors.yahoo_news", return_value=[]))
        prices = self.enterContext(patch("backend.market_vendors.AlphaVantage.equity_prices", return_value=[]))
        news = self.enterContext(patch("backend.market_vendors.AlphaVantage.news", return_value=[]))
        with self.client() as client:
            path = f"/api/v1/instruments/{QQQ}/overview"
            original = client.get(path).raise_for_status().json()
            self.assertEqual(original["marketMeta"]["source"], "yfinance")
            prices.assert_not_called()
            news.assert_not_called()
            for feed in ("equity", "news"):
                client.put(f"{SETTINGS}/feeds/{feed}", json={"vendors": ["alpha_vantage"], "previous": None}).raise_for_status()
            updated = client.get(path).raise_for_status().json()
            self.assertEqual(updated["marketMeta"]["source"], "alpha_vantage")
            self.assertEqual(updated["newsMeta"]["source"], "alpha_vantage")
            prices.assert_called_once()
            news.assert_called_once()
            self.assertNotIn("synthetic-key", client.get(SETTINGS).text)

    def test_key_removal_drops_fx_cache_and_does_not_reuse_overrides_in_demo(self):
        feed = f"{SETTINGS}/feeds/fx"
        key_path = f"{SETTINGS}/credentials/alpha_vantage"
        with self.client() as client, patch("backend.exchange_rates._frankfurter", side_effect=OSError()), \
                patch("backend.exchange_rates.AlphaVantage.usd_rate", return_value=(NOW, 7.2)) as fetch:
            client.put(feed, json={"vendors": ["frankfurter", "alpha_vantage"], "previous": None}).raise_for_status()
            self.assertEqual(client.get(f"{ROOT}/fx").json()["status"], "unavailable")
            client.put(key_path, json={"key": "synthetic-key"}).raise_for_status()
            self.assertEqual(client.get(f"{ROOT}/fx").json()["source"], "alpha_vantage")
            client.delete(key_path).raise_for_status()
            self.assertEqual(client.get(f"{ROOT}/fx").json()["status"], "unavailable")
            fetch.assert_called_once_with("CNY")
        with patch.dict(environ, {"RICHMAN_DATA_MODE": "demo"}), self.client() as demo:
            self.assertEqual(demo.get(f"{ROOT}/fx").json()["source"], "demo")
            settings = demo.get(SETTINGS).json()
            self.assertEqual((settings["feedChoices"], settings["feedOverrides"]), ({}, []))
