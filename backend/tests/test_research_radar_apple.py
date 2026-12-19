from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch

from backend.research_claude import Packet
from backend.research_public import cached_feed, refresh_feed, statement_facts
from backend.research_radar_followup import issuer_check
from backend.research_radar_signals import apple_quarter, earnings
from backend.research_store import ResearchStore
from backend.tests.test_research_apple_cash import NOW, batch

ROLL = NOW.replace(month=10, day=30)


def improved(quarter=4):
    data = batch(quarter)
    end = max(f.date for f in data.facts)
    for f in data.facts:
        if f.date != end:
            continue
        # Apply the same increments to both the quarterly and cumulative statements.
        if f.label == "营业收入":
            f.value += 50e6
        if f.label == "净利润":
            f.value += 30e6
        if f.label == "经营现金流":
            f.value += 30e6
    amounts = {}
    for f in data.facts:
        if f.unit == "USD" and not f.label.startswith("自由现金流"):
            amounts.setdefault((f.start, f.date, f.filed, f.source, f.url, f.basis), {})[f.label] = f.value
    data.facts = [fact for period, values in amounts.items() for fact in statement_facts(values, *period)]
    return data


def packet(data):
    return Packet(focus="quality", subject="XNAS:AAPL", facts=data.facts, demo=False)


class AppleAlerts(TestCase):
    def setUp(self):
        self.store = ResearchStore()
        self.addCleanup(self.store.close)

    def publish(self, data, at):
        with patch("backend.research_public.fetch_public", return_value=data):
            refresh_feed(self.store, "apple_ir", at)
        return cached_feed(self.store, "apple_ir").batch

    def test_single_initial_import_and_later_refresh_are_not_a_new_disclosure(self):
        latest = self.publish(improved(), ROLL)
        self.assertIsNone(latest.appleRollAt)
        self.assertIsNone(earnings("AAPL", packet(latest), ROLL, latest))
        repeat = self.publish(improved(), ROLL + timedelta(days=6))
        self.assertIsNone(repeat.appleRollAt)

    def test_old_quarter_seen_months_ago_cannot_date_a_new_disclosure(self):
        self.publish(batch(3), ROLL - timedelta(days=30))
        late = self.publish(improved(), ROLL)
        self.assertIsNone(late.appleRollAt)

    def test_quarter_bridge_keeps_original_prompt_distinct_from_derived_cash(self):
        self.publish(batch(3), ROLL - timedelta(days=5))
        latest = self.publish(improved(), ROLL)
        self.assertEqual(latest.appleRollAt, ROLL)
        self.assertEqual(apple_quarter(latest, ROLL-timedelta(seconds=1)), (None, None))
        report = packet(latest)
        lead = earnings("AAPL", report, ROLL, latest)
        self.assertTrue(lead)
        self.assertEqual(lead.direction, "opportunity")
        self.assertEqual(lead.observedAt, ROLL)
        self.assertEqual(lead.appleCash.current.operatingCash, 115e6)
        self.assertNotIn(115e6, [f.value for f in lead.packet.facts if f.label == "经营现金流"])
        self.assertIn("首次发现", lead.observation)
        self.assertEqual(lead.packet.facts, report.facts)
        self.assertIsNone(lead.packet.evidence_issue(ROLL))
        repeat = self.publish(improved(), ROLL + timedelta(days=5))
        self.assertEqual(repeat.appleRollAt, ROLL)
        self.assertEqual(earnings("AAPL", packet(repeat), ROLL+timedelta(days=5), repeat).key(), lead.key())
        repeat.appleBaseImported = True
        self.assertIsNone(earnings("AAPL", packet(repeat), ROLL+timedelta(days=5), repeat))

    def test_followup_uses_next_quarter_only_and_rejects_nonmatching_bridge(self):
        self.publish(batch(2), ROLL.replace(month=7)-timedelta(days=5))
        data = self.publish(improved(3), ROLL.replace(month=7))
        lead = earnings("AAPL", packet(data), ROLL.replace(month=7), data)
        self.assertIsNotNone(lead)
        self.publish(improved(3), ROLL-timedelta(days=5))
        later = improved()
        for f in later.facts:
            if f.date == ROLL.date().replace(month=9, day=30):
                if f.label in ("营业收入", "净利润", "经营现金流") and "全年" in f.basis:
                    f.value += 50e6 if f.label == "营业收入" else 30e6
        check = self.publish(later, ROLL)
        followup = list(issuer_check(lead, check, ROLL))[0]
        self.assertEqual(followup.outcome, "support")
        self.assertIn("自由现金流占净利润从上年同期", followup.text)
        # Higher earnings and operating cash alone cannot confirm the original
        # opportunity once the spending increase has absorbed all of the cash.
        stressed = check.model_copy(deep=True)
        for row in stressed.facts:
            if row.date.year == 2026 and row.label == "购置固定资产支出":
                row.value += 160e6
            if row.date.year == 2026 and row.label.startswith("自由现金流"):
                row.value -= 160e6
        downside = list(issuer_check(lead, stressed, ROLL))[0]
        self.assertEqual(downside.outcome, "challenge")
        self.assertIn("同比变化 -", downside.text)
        check.appleBase.facts[0].value += 10e6
        check.appleBase.facts[7].value += 10e6
        self.assertFalse(list(issuer_check(lead, check, ROLL)))

    def test_new_profit_high_with_negative_cash_is_not_a_growth_opportunity(self):
        self.publish(batch(3), ROLL - timedelta(days=5))
        report = improved()
        for f in report.facts:
            if f.date.year == 2026 and f.label == "购置固定资产支出":
                f.value += 125e6
            if f.date.year == 2026 and f.label.startswith("自由现金流"):
                f.value -= 125e6
        latest = self.publish(report, ROLL)
        lead = earnings("AAPL", packet(latest), ROLL, latest)
        self.assertIsNone(lead.packet.evidence_issue(ROLL))
        self.assertEqual(lead.appleCash.current.freeCash, -30e6)
        self.assertEqual(lead.direction, "risk")
        self.assertIn("自由现金流承压", lead.chain)
