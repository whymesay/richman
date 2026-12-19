from datetime import date
from unittest import TestCase

from backend.research_micron import ARCHIVE, latest_release, parse_micron, release_period
from backend.research_public import micron_report


DAY = date(2026, 12, 17)
PATH = ("/news-release/2026/12/17/1234567/14450/en/"
        "micron-technology-inc-reports-record-results-for-the-first-quarter-of-fiscal-2027.html")
URL = "https://rss.globenewswire.com" + PATH


def fixture():
    def row(*cells):
        return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"

    def table(name, *data):
        return ("<table>" + row(name) + row("1st Qtr.", "4th Qtr.", "1st Qtr.")
                + row("December 3,2026", "September 3,2026", "November 27,2025")
                + "".join(data) + "</table>")

    return (table("MICRON TECHNOLOGY, INC.CONSOLIDATED STATEMENTS OF OPERATIONS(In millions, except per share amounts)(Unaudited)",
                  row("Revenue", "$", "100", "$", "91", "$", "80"), row("Gross margin", "52", "53", "54"),
                  row("Operating income", "46", "36", "26"), row("Net income", "40", "30", "20"))
            + table("RECONCILIATION OF GAAP TO NON-GAAP MEASURES, Continued",
                    row("GAAP net cash provided by operating activities", "45", "40", "22"),
                    row("Expenditures for property, plant, and equipment", "(13", ")", "(9", ")", "(7", ")"),
                    row("Investments in capital expenditures, net", "(11)", "(8)", "(6)"),
                    row("Adjusted free cash flow", "34", "32", "16"))).encode()


class MicronTest(TestCase):
    def test_calendar_mapping_and_pinned_annual_announcement(self):
        for nominal, url in ARCHIVE.items():
            published, actual, number = release_period(url)
            self.assertEqual(nominal, actual)
            self.assertTrue(0 < (published - nominal).days <= 45)
            self.assertEqual((11, 2, 5, 8)[number], actual.month)
        annual = ARCHIVE[date(2026, 8, 31)]
        with self.assertRaises(ValueError):
            release_period(annual.replace("/3372366/", "/1234567/"))
        with self.assertRaises(ValueError):
            parse_micron(fixture(), URL.replace("fiscal-2027", "fiscal-2026"), DAY)

    def test_only_exact_relative_issuer_releases_at_cutoff(self):
        html = "".join(f'<a href="{link}">report</a>' for link in (
            PATH, PATH.replace("12/17", "12/18"), PATH.replace("14450", "11223"), "//example.com" + PATH,
        ))
        self.assertEqual(latest_release(html.encode(), DAY), URL)
        with self.assertRaises(ValueError):
            latest_release(html.encode(), date(2026, 12, 16))
        with self.assertRaises(ValueError):
            parse_micron(fixture(), URL.replace("rss.globenewswire.com", "other.org"), DAY)

    def test_select_prior_year_not_previous_quarter_and_preserve_two_cash_definitions(self):
        batch = micron_report(fixture(), URL, DAY)
        self.assertEqual([f.value for f in batch.facts if f.label == "营业收入"], [100000000, 80000000])
        self.assertEqual([f.value for f in batch.facts if "自由现金流" in f.label],
                         [32000000, 34000000, 15000000, 16000000])
        self.assertTrue(all(f.filed == DAY and f.url == URL for f in batch.facts))

    def test_sequential_is_separate_and_reparse_preserves_the_original_vintage(self):
        from datetime import UTC, datetime
        from backend.research_store import ResearchStore
        from backend.research_micron_timing import reparse
        from backend.research_public import snapshot_feed

        row = micron_report(fixture(), URL, DAY)
        self.assertEqual((row.micronPrior.end, row.micronPrior.sales, row.micronPrior.income, row.micronPrior.operatingCash),
                         (date(2026, 9, 3), 91e6, 30e6, 40e6))
        store = ResearchStore()
        self.addCleanup(store.close)
        now = datetime(2026, 12, 18, tzinfo=UTC)
        stamp = datetime(2026, 12, 17, tzinfo=UTC).isoformat()
        with store.connect() as db:
            old = row.model_copy(update={"micronPrior": None})
            db.execute("INSERT INTO public_research_feed VALUES('micron_ir',?,?,'ok',?,?)",
                       (stamp, now.isoformat(), stamp, old.model_dump_json()))
            before = snapshot_feed(db, "micron_ir", now)
            self.assertFalse(reparse(db, fixture() + b" ", now))
            self.assertTrue(reparse(db, fixture(), now))
            self.assertFalse(reparse(db, fixture(), now))
            after = snapshot_feed(db, "micron_ir", now)
            self.assertEqual(after.batch, row)
            self.assertEqual(before.model_copy(update={"batch": row}), after)
            old.historicalImport = True
            db.execute("UPDATE public_research_feed SET data=?", (old.model_dump_json(),))
            self.assertFalse(reparse(db, fixture(), now))

    def test_reject_mixed_dates_signs_or_adjusted_totals(self):
        for old, new in ((b"34", b"39"), (b"1st Qtr.", b"3rd Qtr."), (b"November", b"March"),
                         (b"(13", b"13"), (b"GAAP net cash", b"Adjusted net cash")):
            with self.assertRaises(ValueError):
                micron_report(fixture().replace(old, new, 1), URL, DAY)


def cash_fixture():
    rows = [
        ("MICRON TECHNOLOGY, INC.CONSOLIDATED STATEMENTS OF CASH FLOWS(In millions)(Unaudited)",),
        ("Three months ended", "December 3,2026", "November 27,2025"),
        ("Cash flows from operating activities",),
        ("Net income", "$", "40", "$", "20"),
        ("Adjustments to reconcile net income to net cash provided by operating activities:",),
        ("Depreciation expense and amortization of intangible assets", "3", "2"),
        ("Stock-based compensation", "1", "1"),
        ("(Gain) loss on equity investments, net", "(2", ")", "(1)"),
        ("Change in operating assets and liabilities:",),
        ("Receivables", "(8", ")", "(5)"),
        ("Inventories", "(1)", "1"),
        ("Accounts payable and accrued expenses", "1", "1"),
        ("Other current liabilities", "2", "1"),
        ("Other noncurrent liabilities", "8", "1"),
        ("Other", "1", "1"),
        ("Net cash provided by operating activities", "45", "22"),
        ("Cash flows from investing activities",),
    ]
    return ("<table>" + "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row)
                                    + "</tr>" for row in rows) + "</table>").encode()


class CashStatementTest(TestCase):
    def test_signed_components_sum_and_reproduce_scenario(self):
        from backend.research_micron_timing import cash_facts
        from backend.research_claude import Packet
        from backend.research_micron import CashColumn
        row = micron_report(fixture() + cash_fixture(), URL, DAY)
        first, year_ago = row.micronCash
        self.assertEqual((first.receivables, year_ago.receivables), (-8e6, -5e6))
        self.assertEqual((first.operatingCash - first.income, year_ago.operatingCash - year_ago.income), (5e6, 2e6))
        packet = Packet(focus="quality", subject="美光", facts=row.facts, demo=False)
        self.assertEqual([f.value for f in cash_facts(first, packet)], [-8e6, 8e6, -3e6])
        with self.assertRaises(ValueError):
            cash_facts(year_ago, packet)
        with self.assertRaises(ValueError):
            CashColumn.model_validate({**first.model_dump(), "receivables": 8_000_000})

    def test_unconfirmed_disclosure_does_not_overwrite_primary_figures(self):
        expected = micron_report(fixture(), URL, DAY)
        table = cash_fixture()
        for original, wrong in ((b"Three months", b"Six months"), (b"2025", b"2026"),
                                (b"Receivables", b"Inventories"), (b"40", b"41"),
                                (b"(8", b"(7"), (b"(5)", b"(6)"), (b"Other current", b"Other noncurrent"),
                                (b"In millions", b"In thousands"), (table, table + table)):
            with self.subTest(invalid=original[:30]):
                changed = micron_report(fixture() + table.replace(original, wrong), URL, DAY)
                self.assertEqual(changed.facts, expected.facts)
                self.assertIsNone(changed.micronCash)
