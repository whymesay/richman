from datetime import UTC, datetime, timedelta
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app_from_env
from backend.equity_directory import DirectoryUnavailable, EquityDirectory
from backend.market import NEW_YORK, EquityCatalog
from backend.quote_vendors import _yahoo_ticker


ROOT = "/api/v1/instruments"
ENDPOINT = ROOT + "/directory"
NOW = datetime(2026, 12, 13, 12, tzinfo=UTC)
HEADER = "Nasdaq Traded|Symbol|Security Name|Listing Exchange|Market Category|ETF|Round Lot Size|Test Issue|Financial Status|CQS Symbol|NASDAQ Symbol|NextShares"
ROWS = [
    "Y|AAPL|Apple Inc. - Common Stock|Q|Q|N|100|N|N||AAPL|N",
    "Y|VOOG|Vanguard Growth ETF|P| |Y|100|N||VOOG|VOOG|N",
    "Y|VOO|Vanguard S&P 500 ETF|P| |Y|100|N||VOO|VOO|N",
    "Y|BRK.B|Berkshire Hathaway Inc. Common Stock|N| |N|40|N||BRK.B|BRK.B|N",
    "Y|TSM|Taiwan Semiconductor Manufacturing|N| |N|100|N||TSM|TSM|N",
    "Y|ABC|Example  - Common Stock|Q|Q|N|100|N|N||ABC|N",
    "Y|ZAG|Example Bond ETF|Z| |Y|100|N||ZAG|ZAG|N",
    "Y|TEST|Example test listing|Q|Q|N|100|Y|N||TEST|N",
    "Y|WRNT|Example warrants|Q|Q|N|100|N|N||WRNT|N",
    "Y|WRONG|Example exchange|X|Q|N|100|N|N||WRONG|N",
    "N|HALT|Example not traded|Q|Q|N|100|N|N||HALT|N",
    "Y|AB/C|Example invalid symbol|N| |N|100|N||AB/C|AB/C|N",
]
SELECTION = {"instrumentId": "ARCX:VOO", "name": "Vanguard S&P 500 ETF"}


def payload(now=NOW, rows=ROWS):
    return "\r\n".join([HEADER, *rows, f"File Creation Time: {now.astimezone(NEW_YORK):%m%d%Y%H:%M}|||||", ""])


class DirectoryTest(TestCase):
    def test_filters_tests_unsupported_securities_and_installed_symbols_before_ranking(self):
        load = Mock(return_value=payload())
        directory = EquityDirectory(EquityCatalog(), clock=lambda: NOW, download=load)
        result = directory.find("voo")
        self.assertEqual(result.asOf, NOW)
        self.assertEqual([item.id for item in result.matches], ["ARCX:VOO", "ARCX:VOOG"])
        self.assertEqual(directory.find("aapl").matches, [])
        self.assertEqual({item.id for item in directory.find("ExAmPlE").matches}, {"XNAS:ABC", "BATS:ZAG"})
        self.assertEqual(directory.find("brk-b").matches[0].id, "XNYS:BRK.B")
        self.assertEqual(_yahoo_ticker(directory.lookup("XNYS:BRK.B")), "BRK-B")
        self.assertEqual(directory.find("xnys:tsm").matches[0].symbol, "TSM")
        self.assertEqual(directory.find("Unknown").matches, [])
        load.assert_called_once_with()

    def test_rejects_stale_future_incomplete_and_conflicting_directories(self):
        invalid = (payload(NOW - timedelta(days=8)), payload(NOW + timedelta(days=1)), payload(rows=[]),
                   HEADER, payload().replace("Test Issue", "Test"), payload(rows=[ROWS[2], ROWS[2].replace("500", "510")]))
        for data in invalid:
            with self.subTest(data=data[:24]), self.assertRaises(DirectoryUnavailable):
                EquityDirectory(EquityCatalog(), download=lambda: data, clock=lambda: NOW).find("VOO")

    def test_failed_download_has_bounded_retry_and_cache_expires(self):
        now = NOW
        load = Mock(side_effect=[OSError(), payload(), payload(rows=[ROWS[3]])])
        directory = EquityDirectory(EquityCatalog(), clock=lambda: now, download=load)
        for _ in range(2):
            with self.assertRaises(DirectoryUnavailable):
                directory.find("VOO")
        load.assert_called_once_with()
        now += timedelta(minutes=2)
        self.assertEqual(directory.find("VOO").matches[0].symbol, "VOO")
        now += timedelta(hours=7)
        self.assertEqual(directory.find("VOO").matches, [])
        self.assertEqual(load.call_count, 3)

    def test_refresh_failure_preserves_a_recent_directory_without_rewinding_or_serving_old_listings(self):
        now = NOW
        load = Mock(side_effect=[payload(), OSError(), payload(NOW - timedelta(days=1), [ROWS[3]]), OSError()])
        directory = EquityDirectory(EquityCatalog(), clock=lambda: now, download=load)
        expected = directory.find("VOO")
        now += timedelta(hours=7)
        self.assertEqual(directory.find("VOO"), expected)
        self.assertEqual(directory.lookup("ARCX:VOO").name, SELECTION["name"])
        self.assertEqual(load.call_count, 2)
        now += timedelta(minutes=2)
        self.assertEqual(directory.find("VOO"), expected)
        now += timedelta(days=7)
        with self.assertRaises(DirectoryUnavailable):
            directory.find("VOO")
        self.assertEqual(load.call_count, 4)


class DirectoryApiTest(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.env = self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "live",
            "RICHMAN_RESEARCH_DB": str(Path(directory) / "research.sqlite3"),
            "RICHMAN_EQUITY_VENDORS": "yfinance", "RICHMAN_NEWS_VENDORS": "yfinance",
        }, clear=True))
        self.load = self.enterContext(patch("backend.equity_directory._download", return_value=payload(datetime.now(UTC))))
        self.prices = self.enterContext(patch("backend.market_vendors.yahoo_prices", return_value=[]))
        self.news = self.enterContext(patch("backend.market_vendors.yahoo_news", return_value=[]))

    def client(self):
        return TestClient(create_app_from_env())

    def test_add_vetted_fund_is_persistent_without_triggering_watchlist_or_fetching_prices(self):
        with self.client() as client:
            self.assertNotIn(SELECTION["instrumentId"], client.app.state.research.instruments)
            listing = client.get(ENDPOINT, params={"q": "VOO"}).raise_for_status().json()["matches"][0]
            self.assertEqual(listing["id"], SELECTION["instrumentId"])
            self.assertNotIn(SELECTION["instrumentId"], client.app.state.research.instruments)
            for _ in range(2):
                self.assertEqual(client.post(ENDPOINT, json=SELECTION).raise_for_status().json(), listing)
            self.assertEqual(client.get(ROOT).json().count(listing), 1)
            self.assertEqual([i["symbol"] for i in client.get(ENDPOINT + "?q=VOO").json()["matches"]], ["VOOG"])
            self.assertNotIn(SELECTION["instrumentId"], client.app.state.research.store.watched_instruments())
            self.prices.assert_not_called()
            self.news.assert_not_called()
            self.assertEqual(client.get(ROOT + "/ARCX%3AVOO/overview").raise_for_status().json()["instrument"], listing)
            self.assertEqual(self.prices.call_args.args[0].symbol, "VOO")
            self.assertEqual(self.news.call_args.args[0].id, "ARCX:VOO")
            settings = "/api/v1/research/settings/integrations"
            revision = client.get(settings).raise_for_status().json()["revision"]
            client.put(settings, json={"revision": revision, "changes": {"equityDirectory": "0"}}).raise_for_status()
        with self.client() as client:
            self.assertIn(listing, client.get(ROOT).json())
            self.assertEqual(client.get(ROOT + "/ARCX%3AVOO/overview").raise_for_status().json()["instrument"], listing)
            self.assertEqual(client.get(ENDPOINT + "?q=TSM").json(), {"source": "none", "asOf": None, "matches": []})
        self.load.assert_called_once_with()

    def test_cannot_supply_an_unverified_name_venue_or_identifier(self):
        with self.client() as client:
            for changes, status in (({"name": "wrong name"}, 409), ({"instrumentId": "XNYS:VOO"}, 404),
                                    ({"instrumentId": "XNAS:TEST"}, 404), ({"instrumentId": "../aha"}, 422),
                                    ({"currency": "EUR"}, 422)):
                self.assertEqual(client.post(ENDPOINT, json=SELECTION | changes).status_code, status)
            self.assertEqual(client.get(ENDPOINT, params={"q": " "}).status_code, 422)
            self.assertEqual(client.get(ENDPOINT, params={"q": "a" * 81}).status_code, 422)
            self.assertNotIn("ARCX:VOO", client.app.state.research.instruments)
            self.assertEqual(client.app.state.research.store.added_instruments(), [])
            self.prices.assert_not_called()

    def test_unavailable_directory_does_not_break_local_instruments(self):
        self.load.side_effect = TimeoutError()
        with self.client() as client:
            failure = client.get(ENDPOINT + "?q=VOO")
            self.assertEqual((failure.status_code, failure.json()), (503, {"detail": "instrument_directory_unavailable"}))
            self.assertEqual(client.post(ENDPOINT, json=SELECTION).status_code, 503)
            self.assertIn("XNAS:AAPL", {item["id"] for item in client.get(ROOT).json()})
        self.load.assert_called_once_with()

    def test_offline_mode_never_downloads_or_writes_a_symbol(self):
        self.env["RICHMAN_DATA_MODE"] = "demo"
        with self.client() as client:
            self.assertEqual(client.get(ENDPOINT + "?q=VOO").json(), {"source": "none", "asOf": None, "matches": []})
            response = client.post(ENDPOINT, json=SELECTION)
            self.assertEqual((response.status_code, response.json()), (409, {"detail": "instrument_directory_disabled"}))
        self.load.assert_not_called()
