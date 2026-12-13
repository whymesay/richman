from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.research_store import ResearchStore


ROOT = "/api/v1/research/portfolio"
EQUITY = "XNAS:MU"
NOW = datetime(2026, 12, 2, 16, tzinfo=UTC)


class PortfolioTest(TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "positions.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo",
        }, clear=True))
        self.client = self.enterContext(self.open_client())

    def open_client(self, **kwargs):
        app = create_app(crypto_provider=CryptoMarketProvider.from_env(), research_store=ResearchStore(self.database, **kwargs))
        app.state.research.now = lambda: NOW
        return TestClient(app)

    def view(self):
        return self.client.get(ROOT).raise_for_status().json()

    def test_duplicate_creation_does_not_replace_existing_position(self):
        path = f"{ROOT}/positions?createOnly=true"
        payload = {"instrumentId": EQUITY, "quantity": 10, "entryPrice": 125, "sector": "科技", "leverage": 2}
        saved = self.client.put(path, json=payload).raise_for_status().json()
        duplicate = self.client.put(path, json={"instrumentId": EQUITY, "quantity": 3})
        self.assertEqual((duplicate.status_code, duplicate.json()), (409, {"detail": "position_already_exists"}))
        self.assertEqual(self.view()["positions"], [saved])

    def trade(self, side, quantity, price, fee=0, instrument=EQUITY, **changes):
        payload = {"instrumentId": instrument, "side": side, "quantity": quantity, "price": price, "fee": fee,
                   "revision": self.view()["revision"], **changes}
        return self.client.post(f"{ROOT}/trades", json=payload)

    def test_average_cost_partial_sale_closure_and_reopening_preserve_realized_profit(self):
        purchase = self.trade("buy", 10, 100, 10, note="第一笔").raise_for_status().json()
        self.assertEqual((purchase["before"], purchase["after"]["entryPrice"], purchase["note"]), (None, 101, "第一笔"))
        other = self.trade("buy", 5, 110, 0.5).raise_for_status().json()
        self.assertEqual((other["after"]["quantity"], other["after"]["entryPrice"]), (15, 104.03333333333333))
        partial = self.trade("sell", 6, 120, 1).raise_for_status().json()
        self.assertEqual((partial["after"]["quantity"], partial["after"]["entryPrice"]), (9, other["after"]["entryPrice"]))
        self.assertAlmostEqual(partial["realizedPnl"], 94.8)
        closed = self.trade("sell", 9, 100).raise_for_status().json()
        self.assertIsNone(closed["after"])
        self.assertAlmostEqual(closed["realizedPnl"], -36.3)
        view = self.view()
        self.assertEqual(view["positions"], [])
        self.assertAlmostEqual(view["realizedByCurrency"]["USD"], 58.5)
        self.assertEqual([entry["kind"] for entry in view["operations"]["items"]], ["sell", "sell", "buy", "buy"])
        self.assertEqual(view["operations"]["items"][-1]["recordedAt"], "2026-12-02T16:00:00Z")
        self.trade("buy", 1, 300).raise_for_status()
        with self.open_client() as other_client:
            restored = other_client.get(ROOT).raise_for_status().json()
            self.assertEqual(restored["positions"][0]["entryPrice"], 300)
            self.assertAlmostEqual(restored["realizedByCurrency"]["USD"], 58.5)

    def test_fractional_reductions_and_realized_totals_are_separate_by_currency(self):
        btc = "CRYPTO:BTC-USDT"
        self.trade("buy", 0.1, 100, instrument=btc).raise_for_status()
        self.trade("buy", 0.2, 130, instrument=btc).raise_for_status()
        self.trade("sell", 0.1, 140, 0.5, instrument=btc).raise_for_status()
        self.trade("sell", 0.2, 130, instrument=btc).raise_for_status()
        self.trade("buy", 1, 10).raise_for_status()
        self.trade("sell", 1, 9).raise_for_status()
        self.assertEqual(self.view()["realizedByCurrency"], {"USDT": 3.5, "USD": -1.0})
        self.assertEqual(self.view()["positions"], [])

    def test_overselling_invalid_values_or_duplicate_submissions_never_modify_the_ledger(self):
        self.trade("buy", 2, 100).raise_for_status()
        original = self.view()
        for response, detail in [
            (self.trade("buy", 2, 100, revision=0), "portfolio_changed"),
            (self.trade("sell", 2.01, 100), "position_oversold"),
            (self.trade("sell", 1, 5, instrument="XNAS:AAPL"), "position_oversold"),
            (self.trade("buy", 1e12, 5), "position_out_of_range"),
        ]:
            self.assertEqual((response.status_code, response.json()), (409, {"detail": detail}))
        for bad in (self.trade("buy", 0, 100), self.trade("sell", -1, 100), self.trade("sell", 1, 100, -0.5),
                    self.trade("buy", 1, 0), self.trade("buy", 1, 100, note="x" * 241)):
            self.assertEqual(bad.status_code, 422)
        self.assertEqual(self.view(), original)

    def test_only_one_concurrent_change_can_use_a_revision(self):
        from concurrent.futures import ThreadPoolExecutor

        self.trade("buy", 5, 90).raise_for_status()
        payload = {"instrumentId": EQUITY, "side": "sell", "quantity": 4, "price": 100, "revision": 1}
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: self.client.post(f"{ROOT}/trades", json=payload), range(2)))
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])
        view = self.view()
        self.assertEqual((view["revision"], view["positions"][0]["quantity"], view["realizedByCurrency"]), (2, 1, {"USD": 40}))

    def test_snapshot_edits_require_current_revision_and_do_not_realize_profit(self):
        position = {"instrumentId": EQUITY, "quantity": 3, "sector": "科技", "leverage": 2}
        path = f"{ROOT}/positions"
        self.client.put(path, json=position).raise_for_status()
        for side in ("buy", "sell"):
            response = self.trade(side, 1, 11)
            self.assertEqual((response.status_code, response.json()["detail"]), (409, "position_cost_missing"))
        self.client.put(path, params={"revision": 1}, json={**position, "entryPrice": 10}).raise_for_status()
        self.trade("buy", 1, 14).raise_for_status()
        csv = {"csv": f"instrumentId,quantity\n{EQUITY},8\n"}
        for response in (
            self.client.put(path, params={"revision": 2}, json=position),
            self.client.post(f"{ROOT}/import", params={"revision": 2}, json=csv),
            self.client.delete(f"{path}/{EQUITY}", params={"revision": 2}),
        ):
            self.assertEqual((response.status_code, response.json()["detail"]), (409, "portfolio_changed"))
        imported = self.client.post(f"{ROOT}/import", params={"revision": 3}, json=csv).raise_for_status().json()[0]
        self.assertEqual((imported["entryPrice"], imported["sector"], imported["leverage"], imported["quantity"]), (11, "科技", 2, 8))
        self.assertEqual(self.client.delete(f"{path}/{EQUITY}", params={"revision": 4}).status_code, 204)
        view = self.view()
        self.assertEqual([op["kind"] for op in view["operations"]["items"]], ["remove", "import", "buy", "edit", "create"])
        self.assertEqual((view["revision"], view["realizedByCurrency"]), (5, {}))

    def test_ledger_pagination_does_not_skip_or_repeat_rows_when_writes_have_same_time(self):
        for n in range(24):
            self.client.put(f"{ROOT}/positions", json={"instrumentId": EQUITY, "quantity": n + 1}).raise_for_status()
        page = self.view()["operations"]
        self.assertEqual(len(page["items"]), 20)
        self.trade("buy", 1, 100, instrument="XNAS:AAPL").raise_for_status()
        more = self.client.get(f"{ROOT}/operations", params={"before": page["nextCursor"]}).raise_for_status().json()
        self.assertEqual([op["after"]["quantity"] for op in more["items"]], [4, 3, 2, 1])
        self.assertIsNone(more["nextCursor"])

    def test_legacy_holdings_before_ledger_migration_are_preserved(self):
        self.client.put(f"{ROOT}/positions", json={"instrumentId": EQUITY, "quantity": 1, "entryPrice": 5}).raise_for_status()
        with self.client.app.state.research.store.connect() as db:
            db.execute("DROP TABLE portfolio_operation")
        with self.open_client(read_only=True) as backup:
            archive = backup.get(ROOT).raise_for_status().json()
            self.assertEqual((archive["revision"], archive["positions"][0]["quantity"]), (0, 1))
            self.assertEqual(backup.get(f"{ROOT}/operations").raise_for_status().json(), {"items": [], "nextCursor": None})
        with self.open_client() as upgraded:
            result = upgraded.post(f"{ROOT}/trades", json={"instrumentId": EQUITY, "side": "sell", "quantity": 1,
                                                            "price": 8, "revision": 0}).raise_for_status().json()
            self.assertEqual((result["realizedPnl"], result["after"]), (3, None))
