import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.company_financials import Filing, parse_facts, screen_filings
from backend.company_quality import company_quality, upcoming_earnings
from backend.company_records import Statement, save
from backend.research_earnings_archive import EarningsCalendar, EarningsCalendarRow
from backend.research_store import ResearchStore

AAPL = "XNAS:AAPL"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
COMPANIES = "/api/v1/research/companies"


def filing(year, sales, profit, **kwargs):
    return Filing(
        source="sec", period="quarter", start=date(year, 7, 1), end=date(year, 9, 30),
        filed=date(year, 11, 2), observed=datetime(year, 11, 3, tzinfo=UTC),
        reference=f"sample {year}", url=None, revenue=sales, operating=profit, **kwargs,
    )


class CompanyQualityTest(TestCase):
    def setUp(self):
        self.current = filing(2026, 120, 36, cash=12, capex=6)
        self.base = filing(2025, 100, 20, cash=20, capex=5)

    def test_only_comparable_periods_and_sources_with_known_inputs(self):
        for fields in ({"source": "manual"}, {"period": "annual"}, {"start": date(2025, 7, 10)},
                       {"revenueBasis": "operating"}, {"end": date(2025, 8, 30)},
                       {"observed": NOW + timedelta(days=1)}, {"filed": date(2026, 12, 2)}):
            with self.subTest(fields=fields):
                result = company_quality(AAPL, [self.current, self.base.model_copy(update=fields)], NOW, False)
                self.assertEqual(result.status, "incomparable")
                self.assertIsNone(result.trend)
                self.assertIsNone(result.bridge)
        other = self.base.model_copy(update={"end": date(2025, 9, 29)})
        self.assertEqual(company_quality(AAPL, [self.current, self.base, other], NOW, False).status, "incomparable")
        self.assertEqual(company_quality(AAPL, [self.current, self.base], NOW, True).status, "missing")
        self.assertEqual(company_quality(AAPL, [self.base], NOW, False).status, "stale")

    def test_reconciles_operating_profit_and_preserves_cash_divergence(self):
        result = company_quality(AAPL, [self.base, self.current], NOW, False)
        self.assertEqual((result.status, result.trend), ("ready", "improving"))
        self.assertEqual(result.comparisonAfter, self.current.filed)
        bridge = result.bridge
        self.assertEqual((bridge.growthPct, bridge.marginChangePp), (20, 10))
        self.assertEqual((bridge.revenueEffect, bridge.marginEffect, bridge.operatingChange), (4, 12, 16))
        self.assertEqual((bridge.freeCashFlow, bridge.priorFreeCashFlow, bridge.cashChange), (6, 15, -9))
        # Negative base profits change the sign of the sales contribution.
        result = company_quality(AAPL, [filing(2025, 100, -20), filing(2026, 120, -12)], NOW, False)
        self.assertEqual(result.bridge.revenueEffect, -4)
        self.assertEqual(result.bridge.marginEffect, 12)
        self.assertEqual(result.bridge.operatingChange, 8)
        self.assertIsNone(result.bridge.cashChange)
        self.assertIsNone(result.bridge.grossMarginEffect)
        self.assertIsNone(result.bridge.expenseRatioEffect)

    def test_apple_2025_10k_operating_growth_and_cash_divergence(self):
        # Consolidated statements, USD millions. Retain just the numeric operands
        # in a minimal companyfacts-shaped local fixture, not the whole document.
        # https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm
        ends = ["2024-09-28", "2025-09-27"]
        starts = ["2023-10-01", "2024-09-29"]
        facts = {}
        for name, values in {
            "RevenueFromContractWithCustomerExcludingAssessedTax": [391035, 416161],
            "GrossProfit": [180683, 195201], "OperatingIncomeLoss": [123216, 133050],
            "NetCashProvidedByUsedInOperatingActivities": [118254, 111482],
            "PaymentsToAcquirePropertyPlantAndEquipment": [9447, 12715],
        }.items():
            facts[name] = {"units": {"USD": [
                {"accn": "0000320193-25-000079", "form": "10-K", "val": value * 1_000_000,
                 "filed": "2025-10-31", "start": starts[index], "end": ends[index]}
                for index, value in enumerate(values)
            ]}}
        body = json.dumps({"cik": 320193, "facts": {"us-gaap": facts}}).encode()
        now = datetime(2025, 11, 3, tzinfo=UTC)
        statements = parse_facts(body, "0000320193", now.date(), now)
        result = company_quality(AAPL, statements, now, False)
        self.assertEqual((result.trend, result.current.period), ("improving", "annual"))
        bridge = result.bridge
        self.assertAlmostEqual(bridge.growthPct, 6.425512, places=6)
        self.assertAlmostEqual(bridge.marginChangePp, .460577, places=6)
        self.assertAlmostEqual(bridge.revenueEffect, 7917.26, places=2)
        self.assertAlmostEqual(bridge.grossMarginEffect, 2908.19, places=2)
        self.assertAlmostEqual(bridge.expenseRatioEffect, -991.45, places=2)
        self.assertAlmostEqual(bridge.grossMarginEffect + bridge.expenseRatioEffect, bridge.marginEffect)
        self.assertEqual((bridge.operatingChange, bridge.freeCashFlow, bridge.priorFreeCashFlow,
                          bridge.cashChange), (9834, 98767, 108807, -10040))

    def test_calendar_uses_known_disclosures_and_marks_old_schedules(self):
        row = EarningsCalendarRow(
            id="event-1", instrumentId=AAPL, symbol="AAPL", date=date(2026, 12, 2), confirmed=True,
            source="issuer", actualAvailableAt=None, estimate=None, estimateHistory=[],
        )
        calendar = EarningsCalendar(status="ok", checkedAt=NOW, rows=[row])
        self.assertFalse(upcoming_earnings(calendar, NOW, False)[AAPL].stale)
        calendar.rows = [row, row.model_copy(update={"source": "finnhub:earnings", "actualRevenue": 1})]
        self.assertEqual(upcoming_earnings(calendar, NOW, False), {})
        calendar.rows = [row]
        calendar.checkedAt = NOW - timedelta(days=3)
        self.assertTrue(upcoming_earnings(calendar, NOW, False)[AAPL].stale)
        for fields in ({"source": "demo"}, {"actualAvailableAt": NOW}, {"actualEps": 0},
                       {"date": date(2027, 1, 5)}, {"date": date(2026, 11, 29)},
                       {"vendorUpdatedAt": NOW + timedelta(days=1)}):
            calendar.rows = [row.model_copy(update=fields)]
            self.assertEqual(upcoming_earnings(calendar, NOW, False), {})

    def test_disclosure_uses_new_york_day_and_both_versions_for_comparisons(self):
        prior = self.base.model_copy(update={"filed": date(2026, 11, 29)})
        result = company_quality(AAPL, [self.current, prior], NOW, False)
        self.assertEqual(result.comparisonAfter, prior.filed)
        tomorrow = self.current.model_copy(update={"filed": date(2026, 12, 1)})
        self.assertEqual(company_quality(AAPL, [tomorrow], NOW, False).status, "missing")
        unknown = tomorrow.model_copy(update={"observed": NOW, "filedKnown": False})
        result = company_quality(AAPL, [unknown, self.base], NOW, False)
        self.assertEqual(result.comparisonAfter, date(2026, 11, 30))
        self.assertEqual(result.trend, "improving")
        tiny = self.base.model_copy(update={"revenue": 1e-318})
        self.assertEqual(company_quality(AAPL, [self.current, tiny], NOW, False).status, "partial")

    def test_batch_reads_only_latest_active_manual_filing_and_matching_sec_identity(self):
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "screen.sqlite3")
        self.addCleanup(store.close)
        latest = self.current.model_copy(update={"observed": NOW})
        with store.connect() as db:
            db.execute("INSERT INTO company_sync VALUES (?,?,?,?)", (AAPL, "123", NOW.isoformat(), NOW.isoformat()))
            for i, row in enumerate([self.base, latest]):
                db.execute("INSERT INTO company_filing VALUES (?,?,?,?,?)",
                           (AAPL, "123", str(i), row.observed.isoformat(), row.model_dump_json()))
        scope = False, "XNAS:MSFT"
        draft = Statement(kind="statement", revenue=1, period="quarter", end=self.current.end, filed=self.current.filed,
                          reference="private")
        with store.connect() as db:
            record = save(db, scope, NOW, 0, data=draft)
        with store.connect() as db:
            save(db, scope, NOW, 1, data=draft.model_copy(update={"revenue": 2}), record_id=record.id)
        rows = screen_filings(store, store, {AAPL: "123", scope[1]: None}, NOW, False)
        self.assertEqual([r.revenue for r in rows[scope[1]]], [2])
        self.assertEqual(len(rows[AAPL]), 2)
        with store.connect() as db:
            save(db, scope, NOW, 2, record_id=record.id)
        rows = screen_filings(store, store, {AAPL: "456", scope[1]: None}, NOW, False)
        self.assertEqual(rows, {AAPL: [], scope[1]: []})

    def test_down_mixed_unchanged_and_missing_figures_are_distinct(self):
        for profit, expected in ((12, "weakening"), (21, "mixed"), (16, "mixed"), (None, None)):
            result = company_quality(AAPL, [filing(2026, 80, profit, cash=0), self.base], NOW, False)
            self.assertEqual(result.trend, expected)
            self.assertEqual(result.status, "partial" if profit is None else "ready")
            self.assertIsNone(result.bridge.cashChange)
            self.assertIsNone(result.bridge.freeCashFlow)
        zero = filing(2026, 110, 22, cash=0, capex=0)
        result = company_quality(AAPL, [zero, self.base], NOW, False)
        self.assertEqual(result.trend, "mixed")
        self.assertEqual(result.bridge.cashChange, -15)

    def test_compact_route_matches_company_view_and_never_needs_a_provider(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3")
        app = create_app(research_store=store)
        app.state.research.now = lambda: NOW
        with TestClient(app) as client, patch("backend.company_financials.collect", side_effect=AssertionError("unexpected fetch")):
            compact = client.get(f"{COMPANIES}/XNAS%3AAAPL/quality").raise_for_status().json()
            page = client.get(COMPANIES, params={"instrument": AAPL}).raise_for_status().json()
            self.assertEqual(compact, page["quality"])
            self.assertEqual((compact["demo"], compact["instrumentId"], compact["trend"]), (True, AAPL, "mixed"))
            self.assertEqual(compact["nextEarnings"]["date"], "2026-12-09")
            screen = client.get(COMPANIES + "/quality").raise_for_status()
            self.assertEqual(screen.headers["cache-control"], "no-store")
            by_id = {row["instrumentId"]: row for row in screen.json()["rows"]}
            self.assertNotIn("ARCX:SPY", by_id)
            self.assertEqual(by_id["XNAS:AMZN"]["trend"], "weakening")
            self.assertGreater(by_id["XNAS:GOOGL"]["bridge"]["operatingChange"], 0)
            self.assertLess(by_id["XNAS:GOOGL"]["bridge"]["cashChange"], 0)
            self.assertNotIn("current", by_id[AAPL])
            self.assertEqual(by_id[AAPL]["bridge"], compact["bridge"])
            self.assertEqual(by_id[AAPL]["nextEarnings"], compact["nextEarnings"])
            for key in ("records", "agent", "events", "evidence"):
                self.assertNotIn(key, compact)
            unavailable = client.get(f"{COMPANIES}/ARCX%3ASPY/quality")
            self.assertEqual((unavailable.status_code, unavailable.json()["detail"]), (404, "company_not_found"))
