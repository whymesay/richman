from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.demo import DemoUsEquityProvider
from backend.research_store import ResearchStore

ROOT = "/api/v1/research/cashflow"
ENTRIES = ROOT + "/entries"
BUDGET = ROOT + "/budget"
NOW = datetime(2026, 12, 2, 22, 0, tzinfo=UTC)
DRAFT = dict(day="2026-12-02", kind="expense", category="food", note="午饭", amount=18.25,
             currency="CNY", revision=0)


class CashflowTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo",
        }, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        app = create_app(DemoUsEquityProvider(), crypto_provider=CryptoMarketProvider(), research_store=ResearchStore(self.path))
        self.engine = app.state.research
        self.engine.now = lambda: NOW
        self.engine.fx.reference = Mock(side_effect=AssertionError("No rates are needed"))
        self.client = self.enterContext(TestClient(app))

    def get(self, month="2026-12", currency="CNY"):
        response = self.client.get(ROOT, params={"currency": currency, "month": month}).raise_for_status()
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def add(self, **kwargs):
        response = self.client.post(ENTRIES, json=DRAFT | kwargs).raise_for_status()
        self.assertEqual(response.status_code, 204)

    def test_empty_month_across_year_boundary_and_no_rate_requests(self):
        empty = self.get("2026-01")
        self.assertEqual([item["month"] for item in empty["months"]],
                         ["2025-08", "2025-09", "2025-10", "2025-11", "2025-12", "2026-01"])
        self.assertEqual(empty["revision"], 0)
        self.assertEqual(empty["entries"], [])
        self.assertEqual(empty["months"][-1], {"month": "2026-01", "count": 0, "income": 0, "expenses": 0, "budget": None})
        self.assertEqual(len(self.get("0001-02")["months"]), 2)
        self.engine.fx.reference.assert_not_called()

    def test_amounts_in_minor_units_distinct_currencies_and_no_duplicate_wealth_entries(self):
        self.add(amount=0.1)
        self.add(amount=0.2, revision=1, day="2026-12-01")
        self.add(kind="income", category="salary", amount=6300.35, revision=2, day="2026-12-03")
        self.add(kind="income", category="interest", amount=12.85, currency="USD", revision=3)
        self.add(day="2026-11-30", amount=610, revision=4)
        data = self.get()
        self.assertEqual(data["revision"], 5)
        self.assertEqual([e["day"] for e in data["entries"]], ["2026-12-03", "2026-12-02", "2026-12-01"])
        self.assertEqual(data["months"][-1], {"month": "2026-12", "count": 3, "income": 6300.35, "expenses": 0.3, "budget": None})
        self.assertEqual(data["months"][-2]["expenses"], 610)
        self.assertEqual(self.get(currency="USD")["months"][-1]["income"], 12.85)
        self.assertEqual(self.get(currency="EUR")["entries"], [])
        self.assertEqual(self.client.get("/api/v1/research/wealth").json()["current"]["items"], [])
        self.engine.fx.reference.assert_not_called()

    def test_home_summary_omits_dates_notes_and_details_and_matches_the_ledger(self):
        self.add(note="private item")
        self.add(kind="income", category="interest", amount=13.27, revision=1)
        self.add(currency="USD", revision=2)
        self.add(day="2026-11-30", revision=3)
        self.client.put(BUDGET, json=dict(month="2026-12", currency="CNY", amount=70, revision=4)).raise_for_status()
        response = self.client.get(ROOT + "/summary", params={"month": "2026-12"}).raise_for_status()
        self.assertEqual(response.headers["cache-control"], "no-store")
        ledger = self.get()
        self.assertEqual(response.json(), ledger["months"][-1] | {"currency": "CNY", "demo": True, "revision": ledger["revision"]})
        self.assertNotIn("private item", response.text)
        self.assertEqual(self.client.get(ROOT + "/summary?month=2026-00").status_code, 422)
        self.engine.fx.reference.assert_not_called()

    def test_edit_moves_a_record_to_another_month_and_delete_does_not_affect_the_budget(self):
        self.add()
        budget = dict(month="2026-12", currency="CNY", amount=1200.86, revision=1)
        self.client.put(BUDGET, json=budget).raise_for_status()
        current = self.get()
        path = ENTRIES + "/" + current["entries"][0]["id"]
        edit = DRAFT | dict(day="2026-11-03", kind="income", category="bonus", amount=500, revision=2)
        self.client.put(path, json=edit).raise_for_status()
        self.assertEqual(self.get()["months"][-1], {"month": "2026-12", "count": 0, "income": 0, "expenses": 0, "budget": 1200.86})
        november = self.get("2026-11")
        self.assertIsNone(november["months"][-1]["budget"])
        self.assertEqual(november["months"][-1]["income"], 500)
        self.assertEqual(self.client.delete(path + "?revision=2").status_code, 409)
        self.client.delete(path + "?revision=3").raise_for_status()
        self.assertEqual(self.client.delete(path + "?revision=4").status_code, 404)
        self.assertEqual(self.get("2026-11")["entries"], [])
        self.assertEqual(self.get()["revision"], 4)
        self.assertEqual(self.client.put(BUDGET, json=budget).status_code, 409)
        self.client.put(BUDGET, json=budget | {"revision": 4, "amount": None}).raise_for_status()
        self.assertIsNone(self.get()["months"][-1]["budget"])

    def test_rejects_invalid_days_currency_categories_and_amounts(self):
        for changes in (dict(day="2026-02-29"), dict(day=0), dict(day="2026-12-04"), dict(note="bad\ntext"),
                        dict(kind="income"), dict(category="salary"), dict(amount=-1), dict(amount=0),
                        dict(amount=1.051), dict(amount=True), dict(amount="3.12"), dict(revision=True),
                        dict(currency="USDT"), dict(amount=1e10), dict(accountNumber="invalid")):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.post(ENTRIES, json=DRAFT | changes).status_code, 422)
        for bad_month in ("2026-1", "2026-13", "2026-00", "0000-02", "2026-06-15"):
            self.assertEqual(self.client.get(ROOT, params={"month": bad_month}).status_code, 422)
        self.assertEqual(self.get()["revision"], 0)

    def test_isolates_modes_and_prevents_cross_mode_edit_delete_and_budget_reads(self):
        self.add()
        budget = dict(month="2026-12", currency="CNY", amount=800, revision=1)
        self.client.put(BUDGET, json=budget).raise_for_status()
        demo = self.get()
        path = ENTRIES + "/" + demo["entries"][0]["id"]
        with patch.dict(environ, {"RICHMAN_DATA_MODE": "live"}):
            live = self.get()
            self.assertFalse(live["demo"])
            self.assertEqual(live["entries"], [])
            self.assertIsNone(live["months"][-1]["budget"])
            self.assertEqual(self.client.put(path, json=DRAFT).status_code, 404)
            self.assertEqual(self.client.delete(path + "?revision=0").status_code, 404)
            self.add(note="另一套账")
            self.assertEqual(self.get()["revision"], 1)
        self.assertEqual(self.get(), demo)

    def test_concurrent_edits_cannot_overwrite_the_same_book(self):
        self.get()
        def write(amount):
            return self.client.post(ENTRIES, json=DRAFT | {"amount": amount})

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, (10, 15)))
        self.assertEqual(sorted(item.status_code for item in results), [204, 409])
        self.assertEqual(next(item for item in results if item.status_code == 409).json(), {"detail": "cashflow_changed"})
        self.assertEqual(self.get()["months"][-1]["count"], 1)

    def test_import_preview_handles_bom_quoted_text_and_repeated_rows_without_writes(self):
        self.add()
        sheet = {"csv": "\ufeff日期,收支,分类,金额,币种,备注\r\n"
                 "2026-12-02,支出,餐饮,18.25,cny,午饭\r\n"
                 '2026-12-03,收入,利息分红,9.05,USD,"A,B ""quoted"""\r\n'
                 '2026-12-03,收入,利息分红,9.05,USD,"A,B ""quoted"""\r\n'
                 "2026-11-25,支出,医疗,0.30,CNY,'=SUM(1)\r\n"
                 "2026-11-25,支出,交通,3,CNY,''行程\r\n"}
        response = self.client.post(ROOT + "/import/preview", json=sheet).raise_for_status()
        self.assertEqual(response.headers["cache-control"], "no-store")
        preview = response.json()
        self.assertEqual(preview["issues"], [])
        self.assertEqual([row["duplicate"] for row in preview["rows"]], [True, False, True, False, False])
        self.assertEqual(preview["revision"], 1)
        self.assertEqual(self.get("2026-11")["entries"], [])
        request = sheet | {"revision": preview["revision"]}
        self.assertEqual(self.client.post(ROOT + "/import", json=request).status_code, 204)
        self.assertEqual(self.get()["months"][-1]["count"], 1)
        self.assertEqual(self.get()["revision"], 2)
        self.assertEqual(self.get("2026-11")["months"][-1]["expenses"], 3.3)
        self.assertCountEqual([row["note"] for row in self.get("2026-11")["entries"]], ["=SUM(1)", "'行程"])
        self.assertEqual(self.get(currency="USD")["entries"][0]["note"], 'A,B "quoted"')
        self.assertEqual(self.client.post(ROOT + "/import", json=request).status_code, 409)
        request.update(revision=2)
        self.assertEqual(self.client.post(ROOT + "/import", json=request).json(), {"detail": "cashflow_csv_duplicates"})
        self.assertEqual(self.get()["revision"], 2)
        self.client.post(ROOT + "/import", json=request | {"includeDuplicates": True}).raise_for_status()
        self.assertEqual(self.get(currency="USD")["months"][-1]["count"], 3)
        self.assertEqual(self.get()["revision"], 3)
        self.assertEqual(self.client.get("/api/v1/research/wealth").json()["current"]["items"], [])
        self.engine.fx.reference.assert_not_called()

    def test_import_reports_line_numbers_without_echoing_invalid_values_and_rejects_whole_batch(self):
        sheet = {"csv": "amount,day,kind,category,currency\n"
                 "25,2026-11-09,expense,shopping,HKD\n\n"
                 "0.502,2026-11-09,expense,shopping,HKD\n"
                 "5,2026-02-29,expense,shopping,HKD\n"
                 "2,2026-11-09,expense,salary,HKD\n"
                 "0,2026-11-09,expense,shopping,HKD\n"
                 "1,2026-12-04,expense,shopping,HKD\n"
                 "5,2026-11-09,expense,shopping,USDT\n"
                 "5,2026-11-09,expense,shopping,USD,private\n"
                 "1e2,2026-11-09,expense,shopping,HKD\n"
                 '"5,2026-11-09,expense,shopping,HKD\n'}
        response = self.client.post(ROOT + "/import/preview", json=sheet).raise_for_status()
        self.assertNotIn("private", response.text)
        self.assertEqual([row["line"] for row in response.json()["rows"]], [2])
        self.assertEqual([(row["line"], row["reason"]) for row in response.json()["issues"]],
                         [(4, "amount"), (5, "day"), (6, "category"), (7, "amount"), (8, "future"),
                          (9, "currency"), (10, "fields"), (11, "amount"), (12, "format")])
        result = self.client.post(ROOT + "/import", json=sheet | {"revision": 0})
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.json(), {"detail": "cashflow_csv_invalid"})
        self.assertEqual(self.get("2026-11", "HKD")["entries"], [])
        self.assertEqual(self.get()["revision"], 0)

    def test_import_limits_headers_and_simultaneous_updates(self):
        header = "amount,day,kind,category,currency\n"
        row = "25,2026-11-09,expense,shopping,HKD\n"
        for csv, reason in [(" ", "header"), (header, "empty"), ("day,kind,category,amount,currency,day", "header"),
                            ("day;kind;category;amount;currency", "header"), (header + row * 501, "too_large")]:
            with self.subTest(reason=reason):
                result = self.client.post(ROOT + "/import/preview", json={"csv": csv})
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.json(), {"detail": "cashflow_csv_" + reason})
        sheet = {"csv": header + row}
        preview = self.client.post(ROOT + "/import/preview", json=sheet).raise_for_status().json()
        self.add()
        conflict = self.client.post(ROOT + "/import", json=sheet | {"revision": preview["revision"]})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json(), {"detail": "cashflow_changed"})
        self.assertEqual(self.get("2026-11", "HKD")["entries"], [])
        self.assertEqual(self.get()["revision"], 1)
