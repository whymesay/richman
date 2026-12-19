from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase

from backend.research_claude import Packet
from backend.research_macro_turn import first_print, follow_market, follow_month, follow_quarter, signal
from backend.research_radar_calendar import monthly_window
from backend.research_public import RealYieldDay, monthly_csv
from backend.research_radar import _merge
from backend.research_radar_tracking import questions
from backend.research_rates import TreasuryDay
from backend.research_store import ResearchStore
from backend.research_transmission import paths

NOW = datetime(2026, 12, 19, 16, tzinfo=UTC)


def sample(revised=104, additional="", now=NOW):
    body = ("observation_date,CPIAUCSL,UNRATE\n"
            "2025-11-01,98,4.4\n2025-12-01,99,4.3\n"
            "2026-08-01,100,4.2\n2026-09-01,101,4.1\n2026-10-01,105,4.1\n"
            f"2026-11-01,{revised},4\n" + additional)
    batch = monthly_csv(body.encode(), now.date())
    return SimpleNamespace(state="ok", batch=batch, fetchedAt=now), Packet(
        focus="inflation", subject="美国宏观", facts=batch.facts, demo=False)


class MacroTurnTest(TestCase):
    def setUp(self):
        self.view, self.packet = sample()
        self.lead = signal(self.view, self.packet, NOW)

    def test_reversal_requires_matching_valid_vintage_and_a_new_period(self):
        self.assertEqual(self.lead.observedAt.date(), date(2026, 11, 30))
        self.assertEqual({q[0] for q in questions(self.lead)}, {"macroRates", "macroMonth", "macroQuarter"})
        self.assertIsNone(signal(*sample(106), NOW))
        self.assertIsNone(signal(*sample(105), NOW))
        self.assertIsNone(signal(*sample(), NOW - timedelta(minutes=1)))
        self.assertIsNone(signal(*sample(), NOW + timedelta(days=90)))
        self.view.batch.months[-1].cpi = 30
        self.assertIsNone(signal(self.view, self.packet, NOW))
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            self.assertEqual(_merge(db, [self.lead], {}, NOW), [self.lead])
            revised = signal(*sample(103), NOW)
            self.assertEqual(_merge(db, [revised], {}, NOW), [])
            self.assertEqual(db.execute("SELECT id FROM radar_event").fetchall(), [(self.lead.key(),)])

    def test_staggered_prints_wait_for_same_reference_month(self):
        release, due = monthly_window(self.packet.facts, NOW)
        self.assertEqual(release.periodEnd, date(2026, 12, 31))
        self.assertEqual(release.plannedAt, datetime(2027, 1, 8, 13, 30, tzinfo=UTC))
        self.assertEqual(due, release.plannedAt + timedelta(hours=2))
        self.assertIsNone(first_print(self.view, NOW))
        for record, source in ((".,4.3", "失业率"), ("107,.", "季调 CPI")):
            view, packet = sample(104, f"2026-12-01,{record}\n", due)
            early = first_print(view, due)
            self.assertEqual(early.topic, "macroFirst")
            self.assertTrue(early.title.startswith(source))
            self.assertIsNone(early.packet)
            self.assertIsNone(signal(view, packet, due))
            if record == ".,4.3":
                cpi, attempt = monthly_window(view.batch.facts, due)
                self.assertEqual(cpi.series, "CPI")
                self.assertEqual(attempt, datetime(2027, 1, 13, 15, 30, tzinfo=UTC))
        unchanged, _ = sample(104, "2026-12-01,.,4\n", due)
        self.assertIsNone(first_print(unchanged, due))
        complete, _ = sample(104, "2026-12-01,107,4.3\n", attempt)
        self.assertIsNone(first_print(complete, attempt))

    def test_monthly_change_uses_new_vintage_for_both_levels(self):
        later = NOW + timedelta(days=32)
        view, _ = sample(102, "2026-12-01,103,4.2\n", later)
        result = follow_month(self.lead, view, NOW, later)
        self.assertEqual(result.outcome, "challenge")
        self.assertIn("+0.980%", result.text)
        self.assertIn("修订", result.text)
        self.assertEqual(self.lead.packet.facts[0].value, 104)
        partial, packet = sample(102, "2026-12-01,103,.\n", later)
        self.assertIsNone(signal(partial, packet, later))
        self.assertIsNone(follow_month(self.lead, partial, NOW, later))

    def test_three_month_condition_needs_consecutive_complete_pairs(self):
        later = datetime(2027, 3, 20, tzinfo=UTC)
        prefix = "2026-12-01,103,4.2\n2027-01-01,102,4.3\n"
        for last, expected in (("100,4.2", "challenge"), ("105,3.9", "support"), ("99,3.8", "mixed")):
            view, _ = sample(102, prefix + f"2027-02-01,{last}\n", later)
            check = follow_quarter(self.lead, view, NOW, later)
            self.assertEqual(check.outcome, expected)
            self.assertIn("修订", check.text)
            self.assertEqual(check.through.date(), date(2027, 2, 1))
        for missing in (prefix, prefix + "2027-02-01,101,.\n",
                        prefix.replace("102,4.3", "102,.") + "2027-02-01,101,4.1\n"):
            view, _ = sample(102, missing, later)
            self.assertIsNone(follow_quarter(self.lead, view, NOW, later))

    def test_market_reaction_begins_after_discovery(self):
        days = [NOW.date() + timedelta(days=i) for i in (-1, 2, 3, 4, 5, 9, 10)]
        prices = [TreasuryDay(sessionDate=d, twoYearPct=3, tenYearPct=5 - i/100) for i, d in enumerate(days)]
        rates = [RealYieldDay(sessionDate=d, realPct=2) for d in days]
        later = NOW + timedelta(days=11)
        nominal = SimpleNamespace(state="ok", batch=SimpleNamespace(rates=prices), fetchedAt=later)
        real = SimpleNamespace(state="ok", batch=SimpleNamespace(tips=rates), fetchedAt=later)
        result = follow_market(self.lead, nominal, real, NOW, later)
        self.assertEqual(result.outcome, "support")
        self.assertIn("2026-12-21 至 2026-12-29", result.text)
        self.assertIn("-5.0 bp", result.text)
        del rates[3]
        self.assertIsNone(follow_market(self.lead, nominal, real, NOW, later))

    def test_stages_reference_only_observed_facts(self):
        item = SimpleNamespace(id="a"*32, lead=self.lead, openedAt=NOW, closedAt=None, validUntil=self.lead.expiresAt,
                               result=None)
        path, = paths([item], NOW)
        self.assertEqual(path.key, "prices")
        self.assertEqual({ref.stage for ref in path.refs}, {0, 1})
        self.assertEqual({ref.ref for ref in path.refs}, {f"E{i}" for i in range(1, 9)})
        self.assertEqual(paths([item], item.validUntil), [])
        item.closedAt = NOW
        self.assertEqual(paths([item], NOW), [])
