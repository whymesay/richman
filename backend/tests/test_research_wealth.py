from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.demo import DemoUsEquityProvider
from backend.exchange_rates import FxPoint, FxReference
from backend.research_store import ResearchStore
from backend.research_wealth import WealthConflict, capture, value_wealth
from backend.tests.test_research_terminal import timing_snapshot


ROOT = "/api/v1/research"
URL = f"{ROOT}/wealth"
BALANCES = f"{URL}/balances"
SNAPSHOTS = f"{URL}/snapshots"
QQQ = "XNAS:QQQ"
NOW = datetime(2026, 12, 2, 22, 0, tzinfo=UTC)
BALANCE = dict(name="可用现金", category="cash", currency="CNY", amount=1000.25, revision=0)


class WealthTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_INSTRUMENTS": QQQ,
        }, clear=True))
        path = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        app = create_app(DemoUsEquityProvider(), crypto_provider=CryptoMarketProvider(), research_store=ResearchStore(path))
        self.engine = app.state.research
        self.now = NOW
        self.engine.now = lambda: self.now
        self.client = self.enterContext(TestClient(app))

    def overview(self, currency="CNY"):
        response = self.client.get(URL, params={"currency": currency}).raise_for_status()
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def save(self, current):
        return self.client.post(SNAPSHOTS, json={"currency": current["current"]["currency"], "version": current["version"]})

    def add(self, **fields):
        self.client.post(BALANCES, json=BALANCE | fields).raise_for_status()

    def test_empty_book_does_not_invent_balances_or_query_exchange_rates(self):
        self.engine.fx.references = Mock(side_effect=AssertionError)
        data = self.overview()
        self.assertEqual(data["history"], [])
        self.assertEqual(data["current"]["items"], [])
        self.assertIsNone(data["current"]["totals"])
        self.assertEqual(self.save(data).json(), {"detail": "incomplete_valuation"})
        self.add(amount=0)
        self.assertEqual(self.overview()["current"]["totals"]["netWorth"], 0)
        self.assertEqual(self.overview("JPY")["current"]["totals"]["netWorth"], 0)
        self.add(name="外币账户", amount=0, currency="EUR", revision=1)
        self.assertEqual(self.overview("USD")["current"]["rates"], [])
        self.engine.fx.references.assert_not_called()

    def test_balances_edit_conflicts_negative_net_worth_and_deletion(self):
        self.add()
        self.add(name="账单", category="liability", amount=1400, revision=1)
        book = self.overview()
        current = book["current"]
        self.assertEqual(current["totals"], {"assets": 1000.25, "liabilities": 1400, "netWorth": -399.75})
        key = current["items"][0]["id"]
        path = f"{BALANCES}/{key}"
        self.client.put(path, json=BALANCE | {"amount": 2000.25, "revision": 2}).raise_for_status()
        conflict = self.client.put(path, json=BALANCE | {"amount": 300, "revision": 2})
        self.assertEqual((conflict.status_code, conflict.json()), (409, {"detail": "wealth_changed"}))
        self.assertEqual(self.save(book).json()["detail"], "wealth_changed")
        self.assertEqual(self.client.delete(path + "?revision=1").status_code, 409)
        self.assertEqual(self.overview()["current"]["totals"]["netWorth"], 600.25)
        self.assertEqual(self.client.delete(path + "?revision=3").status_code, 204)
        self.assertEqual(self.client.delete(path + "?revision=4").status_code, 404)
        self.assertEqual(self.overview()["current"]["totals"]["netWorth"], -1400)

    def test_cross_rates_round_once_per_item_and_never_send_amounts_or_names(self):
        self.add(amount=100, currency="USD")
        self.add(amount=12.56, name="储蓄", category="deposit", revision=1, currency="EUR")
        self.add(amount=10.18, name="应付", category="liability", revision=2, currency="EUR")
        def reference(quote):
            rate = {"EUR": 0.91, "CNY": 7.1}[quote]
            return FxReference(quote=quote, source="demo", status="fresh", fetchedAt=NOW,
                               points=[FxPoint(day=NOW.date(), rate=rate)])

        self.engine.fx.references = Mock(side_effect=lambda quotes: {quote: reference(quote) for quote in quotes})
        current = self.overview()["current"]
        self.engine.fx.references.assert_called_once_with(("CNY", "EUR"))
        self.assertEqual([item["value"] for item in current["items"]], [710, 98.0, 79.43])
        self.assertEqual(current["totals"]["netWorth"], 728.57)

    def test_stale_missing_and_mixed_rates_never_produce_a_partial_total(self):
        self.add()
        self.add(currency="USD", revision=1)
        for source, status in (("frankfurter", "fresh"), ("demo", "stale"), ("none", "unavailable")):
            with self.subTest(source=source, status=status):
                self.engine.fx.references = Mock(return_value={"CNY": FxReference(
                    quote="CNY", source=source, status=status, fetchedAt=NOW, points=[FxPoint(day=NOW.date(), rate=7)],
                )})
                book = self.overview()
                self.assertIsNone(book["current"]["totals"])
                self.assertEqual(book["current"]["items"][1]["excluded"], "missing_fx")
                self.assertEqual(self.save(book).status_code, 409)

    def test_snapshot_replays_original_rates_and_entries_and_history_uses_last_utc_version(self):
        self.add(currency="USD")
        first = self.overview()
        record = self.save(first).raise_for_status().json()
        self.assertEqual(record, self.save(first).json())
        self.now += timedelta(minutes=2)
        self.add(amount=0.1, revision=1)
        newer = self.save(self.overview()).json()
        self.assertNotEqual(newer["id"], record["id"])
        self.assertEqual([point["id"] for point in self.overview()["history"]], [newer["id"]])
        self.now += timedelta(days=2)
        third = self.save(self.overview()).json()
        self.assertEqual([point["id"] for point in self.overview()["history"]], [newer["id"], third["id"]])
        self.assertEqual(self.overview("USD")["history"], [])
        path = SNAPSHOTS + "/" + record["id"]
        self.engine.fx.references = Mock(side_effect=AssertionError)
        self.assertEqual(self.client.get(path).json(), record)
        with patch.dict(environ, {"RICHMAN_DATA_MODE": "live"}):
            self.assertEqual(self.overview()["current"]["items"], [])
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_positions_require_consistent_completed_quotes(self):
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": QQQ, "quantity": 2.5}).raise_for_status()
        self.assertEqual(self.overview("USD")["current"]["items"][0]["excluded"], "missing_quote")
        self.client.post(f"{ROOT}/run", json={"period": "intraday"}).raise_for_status()
        observed = self.overview("USD")["current"]
        self.assertTrue(observed["demo"])
        self.assertGreater(observed["totals"]["assets"], 0)
        with patch.dict(environ, {"RICHMAN_DATA_MODE": "live"}):
            mixed = self.overview("USD")["current"]
            self.assertIsNone(mixed["totals"])
            self.assertEqual(mixed["items"][0]["excluded"], "mixed_sources")
            snapshot = timing_snapshot(self.engine.instruments[QQQ], "yfinance", NOW.replace(hour=21), [
                (date(2026, 12, 1), 130), (date(2026, 12, 2), 140),
            ])
            self.engine.store._snapshot = Mock(return_value=snapshot)
            value = self.overview("USD")["current"]
            self.assertEqual(value["totals"]["netWorth"], 350)
            self.now += timedelta(days=1)
            stale = self.overview("USD")["current"]
            self.assertEqual(stale["items"][0]["excluded"], "stale_quote")
            self.assertIsNone(stale["totals"])

    def test_rechecks_portfolio_revision_before_recording(self):
        self.add()
        value, reports = value_wealth(self.engine.store, True, "CNY", self.engine.fx, NOW)
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": QQQ, "quantity": 2}).raise_for_status()
        with self.assertRaisesRegex(WealthConflict, "wealth_changed"):
            capture(self.engine.store, value, reports, value.version(), NOW)
        self.assertEqual(self.overview()["history"], [])

    def test_concurrent_balance_write_cannot_leak_into_a_partially_read_valuation(self):
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": QQQ, "quantity": 2}).raise_for_status()
        self.client.post(f"{ROOT}/run", json={"period": "intraday"}).raise_for_status()
        store = self.engine.store
        original = store._snapshot

        def add_during_price_read(db, key):
            self.assertTrue(db.in_transaction)
            self.add(currency="USD", amount=20)
            return original(db, key)

        with patch.object(store, "_snapshot", side_effect=add_during_price_read):
            value, revision = value_wealth(store, True, "USD", self.engine.fx, NOW)
        self.assertEqual(value.revision, 0)
        self.assertEqual(len(value.items), 1)
        next_value, _ = value_wealth(store, True, "USD", self.engine.fx, NOW)
        self.assertEqual(next_value.revision, 1)
        self.assertEqual(len(next_value.items), 2)
        self.assertAlmostEqual(next_value.totals.netWorth - value.totals.netWorth, 20)
        with self.assertRaisesRegex(WealthConflict, "wealth_changed"):
            capture(store, value, revision, value.version(), NOW)

    def test_parallel_edit_only_commits_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda amount: self.client.post(BALANCES, json=BALANCE | {"amount": amount}), (1, 2)))
        self.assertEqual(sorted(result.status_code for result in results), [204, 409])
        self.assertEqual(self.overview()["current"]["revision"], 1)

    def test_invalid_amounts_currency_and_user_supplied_totals_are_rejected(self):
        for fields in ({"amount": -1}, {"amount": 1.111}, {"amount": True}, {"amount": 1e16}, {"currency": "USDT"},
                       {"category": "equity"}, {"revision": -1}, {"name": "   "}, {"name": "a\nb"}, {"value": 90}):
            with self.subTest(fields=fields):
                self.assertEqual(self.client.post(BALANCES, json=BALANCE | fields).status_code, 422)
        self.assertEqual(self.client.get(URL + "?currency=USDT").status_code, 422)
        self.assertEqual(self.overview()["current"]["revision"], 0)
