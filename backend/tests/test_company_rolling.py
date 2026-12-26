"""Fixed historical and synthetic inputs for the two-year operating comparison."""

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.company_financials import _sample, screen_filings
from backend.company_index import QualityIndex
from backend.company_quality import EarningsDate, QualityRow, company_quality
from backend.company_records import Statement, save
from backend.research_store import ResearchStore
from backend.tests.test_company_sec_cash import CIK, NOW, TAGS, parse, statements

KEY = "XNAS:TEST"


def apple():
    # Same income, CFO and purchases contexts as the 2024 10-K (000123) and
    # comparative columns of the two 10-Qs (000006, 000069) from CIK 320193.
    facts = statements()

    def add(fp, start, end, values):
        suffix, filed = {"FY": ("000123", "2024-11-01"), "Q1": ("000006", "2024-02-02"),
                         "Q2": ("000069", "2024-05-03")}[fp]
        for tag, value in zip(TAGS, values):
            facts[tag]["units"]["USD"].append({
                "accn": "0000320193-24-" + suffix, "fy": 2024, "fp": fp,
                "form": "10-K" if fp == "FY" else "10-Q", "filed": filed,
                "start": start, "end": end, "val": value * 1_000_000,
            })

    add("FY", "2022-09-25", "2023-09-30", (383285, 169148, 114301, 96995, 110543, 10959))
    add("FY", "2023-10-01", "2024-09-28", (391035, 180683, 123216, 93736, 118254, 9447))
    add("Q1", "2022-09-25", "2022-12-31", (117154, 50332, 36016, 29998, 34005, 3787))
    add("Q1", "2023-10-01", "2023-12-30", (119575, 54855, 40373, 33916, 39895, 2392))
    add("Q2", "2022-09-25", "2023-04-01", (211990, 92308, 64334, 54158, 62565, 6703))
    add("Q2", "2023-10-01", "2024-03-30", (210328, 97126, 68273, 57552, 62585, 4388))
    add("Q2", "2023-01-01", "2023-04-01", (94836, 41976, 28318, 24160))
    add("Q2", "2023-12-31", "2024-03-30", (90753, 42271, 27900, 23636))
    return parse(facts)


def quality(rows):
    return company_quality(KEY, rows, NOW, False)


class TrailingTest(TestCase):
    def test_sec_quarter_direction_obscures_trailing_cash_decline(self):
        result = quality(apple())
        self.assertEqual(result.bridge.cashChange, 187)
        rolling = result.rolling
        self.assertEqual((rolling.method, rolling.comparisonAfter), ("rollForward", date(2025, 5, 2)))
        self.assertEqual((rolling.operatingChange, rolling.cashChange), (9124, -3433))
        self.assertAlmostEqual(rolling.marginChangePp, .8284346227)
        self.assertAlmostEqual(rolling.cashMarginChangePp, -2.107731729)
        self.assertAlmostEqual(rolling.growthPct, 4.911391609)
        a, b = result.rollingEvidence.current, result.rollingEvidence.prior
        self.assertEqual((a.revenue, a.operating, a.cash, a.capex), (400366, 127364, 109556, 11070))
        self.assertEqual((b.revenue, b.operating, b.cash, b.capex), (381623, 118240, 110563, 8644))
        self.assertEqual([row.subtract for row in a.terms], [False, False, True])
        self.assertEqual([row.period for row in a.terms], ["annual", "ytd", "ytd"])
        self.assertTrue(all(row.url.startswith("https://www.sec.gov/") for row in a.terms + b.terms))
        compact = QualityRow.from_company(result).model_dump()
        self.assertEqual(compact["rolling"], rolling.model_dump())
        self.assertNotIn("rollingEvidence", compact)
        self.assertNotIn("0000320193", str(compact))

    def test_q1_uses_the_single_quarter_and_missing_capex_never_becomes_zero(self):
        rows = [r for r in apple() if r.filed.year < 2025 or r.filed.month == 1]
        result = quality(rows)
        self.assertEqual(result.rolling.cashChange, -8570)
        self.assertEqual(result.rollingEvidence.current.revenue, 395760)
        next(r for r in rows if r.period == "annual").capex = None
        result = quality(rows)
        self.assertEqual(result.rolling.operatingChange, 7017)
        self.assertIsNone(result.rolling.cashChange)
        self.assertIsNone(result.rolling.cashMarginChangePp)

    def test_refuses_missing_unseen_discontinuous_and_conflicting_ytd(self):
        for changes in ({"url": None}, {"observed": NOW + timedelta(seconds=1)},
                        {"source": "yahoo"}, {"start": date(2023, 10, 2)}):
            rows = apple()
            target = next(r for r in rows if r.end == date(2024, 9, 28))
            rows[rows.index(target)] = target.model_copy(update=changes)
            self.assertIsNone(quality(rows).rolling)
        rows = apple()
        second = next(r for r in rows if r.filed.year == 2024 and r.end == date(2024, 3, 30))
        second.secCash.cumulative.operating += 1
        revised = quality(rows).rolling
        self.assertIsNone(revised.operatingChange)
        self.assertIsNone(revised.trend)
        self.assertEqual(revised.cashChange, -3433)
        second.secCash.cumulative.cash += 1
        self.assertIsNone(quality(rows).rolling.cashChange)
        second.secCash.cumulative.revenue += 1
        self.assertIsNone(quality(rows).rolling)
        rows = apple()
        for row in rows:
            row.secCash = None
        self.assertIsNone(quality(rows).rolling)
        self.assertIsNone(quality(parse(statements())).rolling)

    def test_negative_rolling_purchases_withhold_cash_flow_without_losing_profits(self):
        rows = [r for r in apple() if r.filed.year < 2025 or r.filed.month == 1]
        next(r for r in rows if r.end == date(2024, 9, 28)).capex = 0
        next(r for r in rows if r.end == date(2024, 12, 28)).capex = 1
        result = quality(rows)
        self.assertEqual(result.rolling.operatingChange, 7017)
        self.assertIsNotNone(result.rollingEvidence.current.cash)
        self.assertIsNone(result.rollingEvidence.current.capex)
        self.assertIsNone(result.rolling.cashChange)
        self.assertIsNone(result.rolling.cashMarginChangePp)

    def test_adjacent_quarters_missing_values_and_sales_disagreement(self):
        rows = [r.model_copy(update={"source": "manual"}) for r in _sample(KEY, NOW.date()) if r.period == "quarter"][-8:]
        rows[-1].revenue = rows[-5].revenue - 1
        result = quality(rows)
        self.assertEqual(result.rolling.method, "quarters")
        self.assertGreater(result.rolling.growthPct, 0)
        self.assertLess(result.bridge.growthPct, 0)
        self.assertEqual(result.rollingEvidence.current.revenue, sum(r.revenue for r in rows[-4:]))
        rows[1].cash = None
        self.assertIsNone(quality(rows).rolling.cashChange)
        self.assertIsNotNone(quality(rows).rolling.marginChangePp)
        for changes in ({"end": rows[0].end + timedelta(days=60)}, {"source": "issuer"},
                        {"observed": NOW + timedelta(days=2)}, {"start": rows[0].end}):
            self.assertIsNone(quality([rows[0], rows[1].model_copy(update=changes), *rows[2:]]).rolling)
        self.assertIsNone(quality(rows[1:]).rolling)
        self.assertIsNone(quality([r.model_copy(update={"source": "issuer"}) for r in rows]).rolling)

    def test_annual_reuses_direct_figures_and_avoids_substitution_on_a_newer_quarter(self):
        rows = [r for r in apple() if r.period == "annual"]
        result = quality(rows)
        self.assertEqual(result.rolling.method, "annual")
        self.assertEqual(result.rolling.operatingChange, result.bridge.operatingChange)
        self.assertEqual(result.rolling.cashChange, result.bridge.cashChange)
        self.assertIsNone(quality(rows + parse(statements())).rolling)
        rows[0].url = "https://www.sec.gov/other-10k"
        self.assertIsNone(quality(rows).rolling)


class QualityIndexTest(TestCase):
    def setUp(self):
        self.store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "quality.sqlite")
        self.addCleanup(self.store.close)
        self.index = QualityIndex()
        self.rows = apple()
        with self.store.connect() as db:
            for key in (KEY, "XNAS:AAPL"):
                db.execute("INSERT INTO company_sync VALUES (?,?,?,?)", (key, CIK, NOW.isoformat(), NOW.isoformat()))
                db.executemany("INSERT INTO company_filing VALUES (?,?,?,?,?)",
                               ((key, CIK, str(i), NOW.isoformat(), row.model_dump_json()) for i, row in enumerate(self.rows)))

    def read(self, now=NOW, cik=CIK, calendar=None, demo=False):
        return self.index.read(self.store, self.store, {KEY: cik}, now, demo, calendar or {})[0]

    def test_reuse_rechecks_calendar_and_never_mixes_clocks_identity_or_dataset(self):
        original = self.read()
        self.assertEqual(original.rolling.cashChange, -3433)
        event = EarningsDate(date=date(2025, 5, 20), confirmed=False, source="vendor", checkedAt=NOW, stale=False)
        with patch("backend.company_index.local_statements", side_effect=AssertionError("unnecessary decode")):
            self.assertEqual(self.read(calendar={KEY: event}).nextEarnings, event)
            self.assertIsNone(self.read().nextEarnings)
        self.assertEqual(self.read(cik="unknown").status, "missing")
        self.assertEqual(self.read().status, "ready")
        self.assertTrue(self.read(demo=True).demo)
        self.assertFalse(self.read().demo)
        self.assertEqual(self.read(now=NOW - timedelta(seconds=1)).status, "missing")
        self.assertEqual(self.read().status, "ready")
        self.assertEqual(self.read(now=NOW + timedelta(days=1800)).status, "stale")
        self.assertEqual(self.read().rolling, original.rolling)

    def test_only_updated_filing_is_rebuilt_and_personal_revisions_are_not_cached(self):
        self.read()
        stamp = NOW + timedelta(minutes=2)
        corrected = quality(self.rows).current.model_copy(update={"observed": stamp, "secCash": None})
        with self.store.connect() as db:
            db.execute("INSERT INTO company_filing VALUES (?,?,?,?,?)",
                       (KEY, CIK, "revised", stamp.isoformat(), corrected.model_dump_json()))
        self.assertIsNotNone(self.read().rolling)
        self.assertIsNone(self.read(now=stamp).rolling)
        self.assertIsNone(self.read(now=stamp).bridge.cashChange)
        record = Statement(kind="statement", period="quarter", end=date(2025, 4, 30), filed=NOW.date(),
                           revenue=5, reference="local")
        with self.store.connect() as db:
            saved = save(db, (False, KEY), NOW, 0, data=record)
        self.assertEqual(self.read(now=stamp).source, "manual")
        with self.store.connect() as db:
            save(db, (False, KEY), NOW, 1, record_id=saved.id)
        self.assertEqual(self.read(now=stamp).source, "sec")

    def test_public_quarter_feed_inspected_even_when_the_sqlite_archive_is_unchanged(self):
        ids = {"XNAS:AAPL": CIK}
        with patch("backend.company_financials._issuer", return_value=[]) as issuer:
            for _ in range(2):
                self.index.read(self.store, self.store, ids, NOW, False, {})
            self.assertEqual(issuer.call_count, 2)
        rows = screen_filings(self.store, self.store, ids, NOW, False)
        self.assertEqual(len(rows["XNAS:AAPL"]), len(self.rows))
