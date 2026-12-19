from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend.research_public import international_flows
from backend.research_rotation import _group
from backend.research_treasury_demand import TreasuryPlan, follow
from backend.tests.test_research_claude import NOW
from backend.tests.test_research_tic import table


class TreasuryTest(TestCase):
    def setUp(self):
        self.plan = TreasuryPlan(reportId="a"*32, registeredAt=NOW, first=date(2026, 10, 1),
                                 nextMonth=date(2026, 11, 1), quarterEnd=date(2026, 12, 31),
                                 monthly=(40, 40, -20), etfAnnualRate=60)
        self.later = NOW + timedelta(days=90)
        self.feed = international_flows(table([f"2026-{m:02d}" for m in range(12, 6, -1)]), self.later.date())
        self.net(2, -20)
        self.batch = SimpleNamespace(store=None, get=lambda *args: (None, SimpleNamespace(
            state="ok", batch=self.feed if args[1] == "tic" else None, fetchedAt=self.later)))

    def net(self, i, value):
        rows = self.feed.flows[i].categories
        rows[4].netPurchases += rows[1].netPurchases - value
        rows[1].netPurchases = value

    def test_monthly_sign_even_when_rolling_total_is_positive(self):
        for value, label in [(-10, "净卖出收窄"), (0, "净额为零"), (5, "转为净买入")]:
            self.net(1, value)
            check, = follow(self.batch, self.plan, self.later)
            self.assertIn(label, check.title)
            self.assertEqual(check.netPurchases, value)
            self.assertEqual(check.through.date(), date(2026, 11, 30))
            self.assertEqual(check.outcome == "support", value > 0)
        self.net(4, 39)
        self.assertEqual(list(follow(self.batch, self.plan, self.later)), [])
        self.net(4, 40)
        self.feed.historicalImport = True
        self.assertEqual(list(follow(self.batch, self.plan, self.later)), [])

    def test_full_quarter_reuses_first_check_and_rejects_revisions(self):
        current = _group(date(2026, 12, 31), self.later.date(), [90, 60, 0, -20, 0, 40, 0, 40])
        prior = _group(date(2026, 9, 30), self.later.date(), [100, 60, 0, 40, 0, 40, 0, 40])
        with patch("backend.research_rotation.packet_for", return_value=SimpleNamespace(facts=current + prior)):
            month, quarter = follow(self.batch, self.plan, self.later)
            self.assertEqual((quarter.kind, quarter.outcome), ("treasuryQuarter", "support"))
            prior[1].value = 59
            self.assertEqual(list(follow(self.batch, self.plan, self.later)), [month])
            self.net(1, 30)
            self.assertEqual(list(follow(self.batch, self.plan, self.later, month)), [])
