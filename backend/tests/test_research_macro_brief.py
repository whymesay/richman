from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

from backend.research_claude import ClaudeError, _parse
from backend.research_fomc import PolicyDecision
from backend.research_macro_brief import valid_macro_brief
from backend.research_public import PublicBatch, decision_key, monthly_csv, refresh_feed
from backend.research_public_packets import public_packet
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import result
from backend.tests.test_research_real_rates import NOW, RATES, TIPS


CSV = b"""observation_date,CPIAUCSL,UNRATE
2026-07-01,210,4.1
2026-08-01,213,4.3
2026-09-01,218,4.2
2026-10-01,212,4.0
"""


class MacroBriefTest(TestCase):
    def setUp(self):
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.prices = monthly_csv(CSV, NOW.date())

    def seed(self, tips=TIPS):
        with patch("backend.research_public.fetch_public", side_effect=[
            self.prices, PublicBatch(facts=[], rates=RATES, fingerprint="curves"),
            PublicBatch(facts=[], tips=tips, fingerprint="tips"),
        ]):
            for key in ("fred", "treasury", "tips"):
                refresh_feed(self.store, key, NOW)

    def test_compares_only_aligned_monthly_and_rate_windows_with_optional_decision(self):
        self.seed()
        with patch("backend.research_public.fetch_public", side_effect=AssertionError):
            _, packet = public_packet(self.store, "macroBrief", NOW)
            self.assertEqual(len(packet.facts), 15)
            self.assertIsNone(packet.evidence_issue(NOW))
        day = date(2026, 11, 20)
        with patch("backend.research_public.fetch_public", side_effect=[
            PublicBatch(facts=[], meetings=[day], fingerprint="dates"),
            PublicBatch(facts=[], decision=PolicyDecision(dateOfStatement=day, lowerBp=300, upperBp=325,
                                                           changeBp=0), fingerprint="statement"),
        ]):
            refresh_feed(self.store, "fomc", NOW)
            refresh_feed(self.store, decision_key(day), NOW)
        _, packet = public_packet(self.store, "macroBrief", NOW)
        self.assertEqual(len(packet.facts), 18)
        self.assertEqual(packet.facts[-1].value, 0)
        self.assertLess(len(packet.prompt().encode()), 5000)
        self.assertNotIn("https://", packet.prompt())
        for refs in (["E2", "E5"], ["E2", "E6", "E14"], ["E2", "E5", "E7"]):
            payload = result()
            payload["structured_output"]["observation"]["refs"] = refs
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, packet, "id", NOW)
        payload["structured_output"]["observation"]["refs"] = ["E2", "E5", "E14"]
        _parse(payload, packet, "id", NOW)
        for index, update in ((0, {"basis": "arbitrary"}), (4, {"start": day}), (12, {"value": 123}),
                              (16, {"value": 0}), (17, {"date": day - timedelta(days=1)})):
            facts = packet.facts.copy()
            facts[index] = facts[index].model_copy(update=update)
            self.assertFalse(valid_macro_brief(facts))

    def test_rejects_incomplete_latest_pair_and_mismatched_month(self):
        self.seed(TIPS[:-1])
        self.assertEqual(public_packet(self.store, "macroBrief", NOW), ("empty", None))
        self.prices.facts[-1].date = date(2026, 8, 1)
        self.prices.facts[4].date = date(2026, 8, 1)
        next_day = NOW + timedelta(days=1)
        with patch("backend.research_public.fetch_public", side_effect=[
            PublicBatch(facts=[], tips=TIPS, fingerprint="tips2"), self.prices,
        ]):
            refresh_feed(self.store, "tips", next_day)
            refresh_feed(self.store, "fred", next_day)
        self.assertEqual(public_packet(self.store, "macroBrief", next_day), ("empty", None))
