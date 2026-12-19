from datetime import UTC, date, datetime, timedelta
from unittest import TestCase

from backend.research_micron_collection import CollectionPlan, follow
from backend.research_public import micron_report
from backend.tests.test_research_micron import DAY, URL, cash_fixture, fixture


NOW = datetime(2027, 3, 22, tzinfo=UTC)
SECOND = URL.replace("first-quarter", "second-quarter").replace("2026/12/17", "2027/03/21")


def table(name, *rows):
    return ("<table>" + "".join("<tr>" + "".join(f"<td>{x}</td>" for x in row) + "</tr>"
                                for row in ((name,), *rows)) + "</table>").encode()


def report():
    dates = ("March 4,2027", "December 3,2026", "February 26,2026")
    labels = ("2nd Qtr.", "1st Qtr.", "2nd Qtr.")
    issuer = "MICRON TECHNOLOGY, INC.CONSOLIDATED "
    return (table(issuer + "STATEMENTS OF OPERATIONS(In millions, except per share amounts)(Unaudited)",
                  (*labels, "Six Months Ended"), (*dates, dates[0], dates[2]),
                  ("Revenue", 120, 100, 90, 220, 170), ("Gross margin", 70, 52, 50, 122, 104),
                  ("Operating income", 60, 46, 35, 106, 61), ("Net income", 50, 40, 25, 90, 45))
            + table("RECONCILIATION OF GAAP TO NON-GAAP MEASURES, Continued", labels, dates,
                    ("GAAP net cash provided by operating activities", 60, 45, 29),
                    ("Expenditures for property, plant, and equipment", "(15)", "(13)", "(10)"),
                    ("Investments in capital expenditures, net", "(13)", "(11)", "(8)"),
                    ("Adjusted free cash flow", 47, 34, 21))
            + table(issuer + "STATEMENTS OF CASH FLOWS(In millions)(Unaudited)",
                    ("Six Months Ended", dates[0], dates[2]), ("Cash flows from operating activities",),
                    ("Net income", 90, 45),
                    ("Adjustments to reconcile net income to net cash provided by operating activities:",),
                    ("Depreciation expense and amortization of intangible assets", 5, 3),
                    ("Stock-based compensation", 2, 1),
                    ("Change in operating assets and liabilities:",),
                    ("Receivables", "(5)", "(2)"), ("Inventories", 0, 1),
                    ("Accounts payable and accrued expenses", 2, 1), ("Other current liabilities", 1, 1),
                    ("Other noncurrent liabilities", 10, 1), ("Other", 0, 0),
                    ("Net cash provided by operating activities", 105, 51), ("Cash flows from investing activities",))
            + table(issuer + "BALANCE SHEETS(In millions)(Unaudited)",
                    ("As of", *dates[:2], "September 3,2026"),
                    ("Cash and equivalents", 20, 18, 14), ("Receivables", 40, 45, 32),
                    ("Inventories", 10, 9, 10), ("Total current assets", 88, 80, 70),
                    ("Total assets", 180, 160, 150), ("Total current liabilities", 30, 35, 33),
                    ("Total liabilities", 100, 100, 90), ("Total equity", 80, 60, 60),
                    ("Total liabilities and equity", 180, 160, 150)))


class CollectionTest(TestCase):
    def setUp(self):
        q1 = micron_report(fixture() + cash_fixture(), URL, DAY)
        self.plan = CollectionPlan(reportId="a"*32, registeredAt=datetime(2026, 12, 18, tzinfo=UTC),
                                   sales=100e6, receivables=45e6, end=q1.micronCash[0].end,
                                   columns=q1.micronCash, cashAfterSpend=32e6)
        self.batch = micron_report(report(), SECOND, NOW.date())

    def test_half_year_less_first_not_prior_fiscal_year(self):
        self.assertIsNone(self.batch.micronCash)
        self.assertEqual(self.batch.micronHalf[0].receivables, -5e6)
        self.assertEqual([b.receivables for b in self.batch.balance], [40e6, 45e6])
        result = follow(self.plan, self.batch, NOW, NOW)
        self.assertEqual(result.outcome, "support")
        self.assertIn("应收调整 +0.03", result.text)
        self.assertIn("单季经营现金流减净利润 +0.08", result.text)
        self.assertIn("从 0.32 变为 0.45", result.text)

    def test_unfavorable_or_incomplete_signs(self):
        flat = report().replace(b"Receivables</td><td>40", b"Receivables</td><td>45")
        self.assertEqual(follow(self.plan, micron_report(flat, SECOND, NOW.date()), NOW, NOW).outcome, "mixed")
        weak = flat.replace(b"(5)", b"(16)").replace(b"noncurrent liabilities</td><td>10",
                                                       b"noncurrent liabilities</td><td>21")
        self.assertEqual(follow(self.plan, micron_report(weak, SECOND, NOW.date()), NOW, NOW).outcome, "challenge")

    def test_mismatched_restatement_invalidates_test(self):
        for before, after in [(b"Six Months Ended</td><td>March", b"Three Months Ended</td><td>March"),
                              (b">105<", b">104<"), (b">45</td><td>32", b">43</td><td>32"),
                              (b"September 3,2026", b"September 3,2025"), (b">90</td><td>45", b">91</td><td>45"),
                              (b">150<", b">151<"), (b">29<", b">28<")]:
            with self.subTest(before=before):
                raw = report().replace(before, after)
                if before == b">29<":
                    raw = raw.replace(b">21<", b">20<")
                self.assertIsNone(follow(self.plan, micron_report(raw, SECOND, NOW.date()), NOW, NOW))
        self.assertIsNone(follow(self.plan, self.batch, NOW + timedelta(seconds=1), NOW))
        self.batch.historicalImport = True
        self.assertIsNone(follow(self.plan, self.batch, NOW, NOW))
