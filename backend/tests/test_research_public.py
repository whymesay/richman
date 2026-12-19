from datetime import UTC, date, datetime, timedelta
import json
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_public import (
    FRED_MONTHLY_URL, cached_feed, company_facts, fetch_public, monthly_csv,
    monthly_facts, refresh_feed, treasury_curve,
)
from backend.research_sources import MacroPoint
from backend.research_store import ResearchStore


NOW = datetime(2026, 12, 10, 1, tzinfo=UTC)
CIK = "0000320193"


def curve(rows):
    xml = '<feed xmlns="urn:atom"><title>DailyTreasuryYieldCurveRateData</title>'
    for day, short, long in rows:
        xml += f"""<entry><content><properties xmlns="urn:rates">
          <NEW_DATE>2026-12-{day:02d}T00:00:00</NEW_DATE><BC_3MONTH>4.5</BC_3MONTH>
          <BC_2YEAR>{short}</BC_2YEAR><BC_5YEAR>4.1</BC_5YEAR>
          <BC_10YEAR>{long}</BC_10YEAR><BC_30YEAR>5</BC_30YEAR>
        </properties></content></entry>"""
    return (xml + '</feed>').encode()


def filing(value, **kwargs):
    return {"start": "2026-04-01", "end": "2026-06-30", "filed": "2026-07-23", "form": "10-Q",
            "accn": "0000320193-26-000018", "val": value, **kwargs}


def company(**items):
    gaap = {k: {"units": {"USD": values}} for k, values in items.items()}
    return json.dumps({"cik": int(CIK), "facts": {"us-gaap": gaap}}).encode()


CSV = b"""observation_date,CPIAUCSL,UNRATE
2025-11-01,200,5.1
2026-08-01,205,5
2026-09-01,207,4.8
2026-10-01,210,
2026-11-01,212.1,4.7
2026-12-01,500,50
"""


class PublicTest(TestCase):
    def test_curve_same_date_exact_basis_points_and_completed_ny_date(self):
        body = curve([(9, 99, 99), (8, 8, ""), (7, 4.03, 4.29), (6, 4, 4), (5, 4, 4),
                      (4, 4, 4), (3, 4, 4), (2, 4, 4.2), (1, 4, 4.4)])
        with patch("backend.research_public._client", return_value=httpx.Client(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body)))):
            data = fetch_public("treasury", NOW)
        self.assertEqual([f.value for f in data.facts[5:]], [26, 3, 9, 6])
        self.assertEqual({f.date for f in data.facts}, {date(2026, 12, 7)})
        self.assertEqual(data.facts[-1].start, date(2026, 12, 2))

    def test_year_boundary_uses_cached_prior_year_once_and_respects_withdrawals_and_gaps(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        start = datetime(2027, 1, 1, 16, tzinfo=UTC)
        prior = treasury_curve(curve([(d, 3.99, 4.41) for d in (24, 28, 29, 30, 31)]), date(2026, 12, 31))

        def january(days):
            return treasury_curve(curve([(d, 4.01, 4.40) for d in days]).replace(b"2026-12-", b"2027-01-"),
                                  date(2027, 1, 31))

        with patch("backend.research_public.fetch_public",
                   side_effect=[prior, january([4]), january([5]), january([15])]) as fetch:
            for offset in (0, 4):
                refresh_feed(store, "treasury", start + timedelta(days=offset))
            batch = cached_feed(store, "treasury").batch
            self.assertEqual([f.value for f in batch.facts[6:]], [2, -1, -3])
            self.assertEqual(batch.facts[-1].start, date(2026, 12, 24))
            self.assertEqual(batch.facts[-1].date, date(2027, 1, 4))
            self.assertEqual(len(batch.previous.facts), 6)
            refresh_feed(store, "treasury", start + timedelta(days=5))
            later = cached_feed(store, "treasury").batch
            self.assertNotIn(date(2027, 1, 4), [r.sessionDate for r in later.rates])
            self.assertEqual(later.facts[-1].start, date(2026, 12, 24))
            refresh_feed(store, "treasury", start + timedelta(days=15))
            self.assertEqual(len(cached_feed(store, "treasury").batch.facts), 6)
            self.assertEqual(fetch.call_count, 4)
        self.assertEqual(len(january([4, 5, 6, 7, 8, 18]).facts), 6)

    def test_curve_rejects_conflicts_untrusted_xml_and_empty_data(self):
        for body in [curve([(7, 4, 4), (7, 4, 5)]), b'<!DOCTYPE foo>' + curve([]),
                     curve([(7, "NaN", 1)]), curve([(7, 1, 110)]), b"x" * 1048577]:
            with self.assertRaises(ValueError):
                treasury_curve(body, NOW.date())

    def test_monthly_download_one_request_no_secrets_or_cross_gap_comparison(self):
        calls = []

        def capture(request):
            calls.append(str(request.url))
            return httpx.Response(200, content=CSV)

        with patch("backend.research_public._client", return_value=httpx.Client(transport=httpx.MockTransport(capture))):
            data = fetch_public("fred", NOW, "private-contact")
        self.assertEqual(calls, [FRED_MONTHLY_URL])
        facts = {fact.label: fact for fact in data.facts}
        self.assertEqual(facts["美国 CPI 环比变化"].value, 1)
        self.assertEqual(facts["美国 CPI 同比变化"].value, 6.05)
        self.assertNotIn("美国失业率环比变化", facts)
        change = facts["美国失业率同比变化"]
        self.assertEqual((change.value, change.unit, change.date), (-0.4, "个百分点", date(2026, 11, 1)))
        for body in (CSV.replace(b'UNRATE', b'OTHER'), CSV.replace(b'5.1', b'nan'), CSV + b'2026-11-01,211,4.7'):
            with self.assertRaises(ValueError):
                monthly_csv(body, NOW.date())

    def test_skip_differing_vintages(self):
        rows = [MacroPoint(date=date(2026, month, 1), value=200, vintageDate=date(2026, 12, month-8))
                for month in (10, 11)]
        self.assertEqual(len(monthly_facts("CPIAUCSL", rows, NOW.date())), 1)

    def test_same_period_and_accession_only_no_ytd_cash(self):
        body = company(Revenues=[filing(400)], NetIncomeLoss=[filing(50), filing(50)],
                       GrossProfit=[filing(101), filing(102)],
                       OperatingIncomeLoss=[filing(62, filed="2027-02-01")],
                       NetCashProvidedByUsedInOperatingActivities=[filing(70, start="2026-01-01")],
                       PaymentsToAcquirePropertyPlantAndEquipment=[filing(20)])
        batch = company_facts(body, CIK, NOW.date())
        self.assertEqual({f.label: f.value for f in batch.facts},
                         {"营业收入": 400, "净利润": 50, "净利率": 12.5, "购置固定资产支出": 20})
        self.assertTrue(all(f.url.endswith("0000320193-26-000018-index.htm") for f in batch.facts))
        with self.assertRaises(ValueError):
            company_facts(body, "0000000001", NOW.date())

    def test_yearly_53_week_cash_flow_can_be_negative(self):
        def annual(value):
            return filing(value, form="10-K", start="2024-12-23", end="2025-12-28", filed="2026-02-01")
        body = company(NetCashProvidedByUsedInOperatingActivities=[annual(100)],
                       PaymentsToAcquirePropertyPlantAndEquipment=[annual(150)])
        facts = company_facts(body, CIK, NOW.date()).facts
        self.assertEqual(facts[-1].value, -50)
        self.assertTrue(all("全年" in fact.basis for fact in facts))

    def test_sec_ytd_cash_keeps_issuer_period_with_explicit_fiscal_quarter(self):
        def half(value, year=2026, fp="Q2"):
            return filing(value, start=f"{year}-01-01", end=f"{year}-06-30", fp=fp)

        body = company(Revenues=[filing(300), half(500), half(400, 2025)],
                       NetIncomeLoss=[filing(60), half(100), half(80, 2025)],
                       NetCashProvidedByUsedInOperatingActivities=[half(120), half(90, 2025)],
                       PaymentsToAcquirePropertyPlantAndEquipment=[half(70), half(50, 2025)])
        facts = company_facts(body, CIK, NOW.date()).facts
        quarter = {f.label: f.value for f in facts if "单季" in f.basis}
        self.assertEqual(quarter, {"营业收入": 300, "净利润": 60, "净利率": 20})
        cash = [f for f in facts if f.label.startswith("自由现金流")]
        self.assertEqual([f.value for f in cash], [50, 40])
        self.assertTrue(all("财年累计 6 个月" in f.basis for f in cash))
        wrong = company(Revenues=[filing(300)], NetIncomeLoss=[half(100, fp="Q3")])
        self.assertEqual(len(company_facts(wrong, CIK, NOW.date()).facts), 1)

    def test_sec_nine_months_excludes_previous_quarter_cumulatives(self):
        def third(value, start):
            return filing(value, start=start, end="2026-09-30", filed="2026-11-02", fp="Q3",
                          accn="0000320193-26-000019")

        body = company(Revenues=[third(400, "2026-07-01"), third(900, "2026-01-01"),
                                 filing(500, start="2026-01-01", fp="Q2")])
        facts = company_facts(body, CIK, NOW.date()).facts
        self.assertEqual([f.value for f in facts], [400, 900])
        self.assertIn("财年累计 9 个月", facts[-1].basis)

    def test_comparative_column_preferred_and_partial_amendment_never_spliced(self):
        comparable = filing(350, start="2025-04-01", end="2025-06-30")
        invalid = filing(999, start="2025-04-14", end="2025-06-30")
        different = {**comparable, "accn": "0000320193-26-000022", "filed": "2026-08-01", "val": 355}
        body = company(Revenues=[filing(400), comparable, invalid, different])
        self.assertEqual([f.value for f in company_facts(body, CIK, NOW.date()).facts], [400, 350])
        amended = filing(49, filed="2026-08-15", form="10-Q/A", accn="0000320193-26-000028")
        body = company(Revenues=[filing(400)], NetIncomeLoss=[filing(50), amended])
        facts = company_facts(body, CIK, NOW.date()).facts
        self.assertEqual([(f.label, f.value) for f in facts], [("净利润", 49)])
        self.assertIn("10-Q/A", facts[0].basis)

    def test_one_accession_conflicting_durations_prefer_verified_coverage_not_latest_start(self):
        body = company(Revenues=[filing(400), filing(500, start="2026-04-03")], NetIncomeLoss=[filing(50)])
        facts = company_facts(body, CIK, NOW.date()).facts
        self.assertEqual([f.value for f in facts], [400, 50, 12.5])
        with self.assertRaisesRegex(ValueError, "empty_filing"):
            company_facts(company(Revenues=[filing(400), filing(500, start="2026-04-03")]), CIK, NOW.date())

    def test_cooldown_across_failures_and_reject_older_observations(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        current = treasury_curve(curve([(8, 2, 5)]), NOW.date())
        older = treasury_curve(curve([(7, 2, 4)]), NOW.date())
        with patch("backend.research_public.fetch_public", side_effect=[current, None, older]) as fetch:
            refresh_feed(store, "treasury", NOW)
            refresh_feed(store, "treasury", NOW + timedelta(hours=5))
            self.assertEqual(fetch.call_count, 1)
            refresh_feed(store, "treasury", NOW + timedelta(hours=6))
            refresh_feed(store, "treasury", NOW + timedelta(hours=6, minutes=14))
            self.assertEqual(fetch.call_count, 2)
            refresh_feed(store, "treasury", NOW + timedelta(hours=6, minutes=15))
            self.assertEqual(fetch.call_count, 3)
        view = cached_feed(store, "treasury")
        self.assertEqual((view.state, view.fetchedAt, view.batch), ("unavailable", NOW, current))

    def test_request_quota_counts_fallback_failures_and_raw_bytes_once(self):
        from backend.research_public import public_usage

        store = ResearchStore()
        self.addCleanup(store.close)
        calls = []
        body = CSV

        def capture(request):
            calls.append(str(request.url))
            if request.url.host == "fred.stlouisfed.org":
                return httpx.Response(200, stream=httpx.ByteStream(body))
            return httpx.Response(404)

        def client():
            return httpx.Client(transport=httpx.MockTransport(capture))

        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "2"}), patch(
                "backend.research_public._client", side_effect=client):
            refresh_feed(store, "fred", NOW)
            refresh_feed(store, "fred", NOW)
            refresh_feed(store, "microsoft_ir", NOW)
            self.assertEqual(len(calls), 2)
            self.assertEqual(cached_feed(store, "microsoft_ir").state, "unavailable")
            usage = public_usage(store, "fred", NOW)
            self.assertEqual(usage.requestsToday, 2)
            self.assertEqual(usage.sourceRequestsToday, 1)
            self.assertEqual(usage.bodyBytesToday, len(body))
            next_day = NOW + timedelta(days=1)
            self.assertEqual(public_usage(store, "fred", next_day).requestsToday, 0)
            refresh_feed(store, "microsoft_ir", next_day)
            self.assertEqual(len(calls), 4)
            self.assertEqual(public_usage(store, "microsoft_ir", next_day).sourceRequestsToday, 2)

    def test_directory_does_not_use_the_last_request_if_the_release_will_be_unavailable(self):
        from backend.research_public import public_usage, source_overviews

        store = ResearchStore()
        self.addCleanup(store.close)
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}), patch(
                "backend.research_public._client", return_value=httpx.Client(
                    transport=httpx.MockTransport(lambda _: self.fail("network access")))):
            refresh_feed(store, "micron_ir", NOW)
            usage = public_usage(store, "micron_ir", NOW)
            self.assertEqual((usage.requestsToday, usage.minRequests), (0, 2))
        with patch("backend.research_public._client", return_value=httpx.Client(transport=httpx.MockTransport(
                lambda _: httpx.Response(200, stream=httpx.ByteStream(CSV))))):
            refresh_feed(store, "fred", NOW)
        cards = source_overviews(store, ["fred", "micron_ir", "tic"], NOW)
        self.assertEqual(cards["fred"].bodyBytesToday, len(CSV))
        self.assertEqual(cards["fred"].latestDates, [date(2026, 11, 1)])
        self.assertEqual(cards["fred"].checkedAt, NOW)
        self.assertEqual(cards["micron_ir"].state, "unavailable")
        self.assertEqual(cards["tic"].state, "empty")
        self.assertFalse(source_overviews(store, ["fred"], NOW + timedelta(days=1))["fred"].requestsToday)

    def test_invalid_or_zero_data_quota_never_opens_a_network_connection(self):
        for limit in ("0", "-1", "oops", "9999"):
            store = ResearchStore()
            self.addCleanup(store.close)
            with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": limit}), patch(
                    "backend.research_public._client", return_value=httpx.Client(
                        transport=httpx.MockTransport(lambda _: self.fail("network access")))):
                refresh_feed(store, "fred", NOW)
                self.assertEqual(cached_feed(store, "fred").state, "unavailable")
