from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase

from backend.research_claude import ClaudeError, _parse
from backend.research_public import etf_report, international_flows
from backend.research_rotation import direction, packet_for, rotation_facts, signal
from backend.tests.test_research_claude import NOW, result
from backend.tests.test_research_etf import data
from backend.tests.test_research_tic import table


class RotationTest(TestCase):
    def setUp(self):
        self.etf = etf_report(data(), NOW.date())
        self.tic = international_flows(table([f"2026-{m:02d}" for m in range(10, 3, -1)]), NOW.date())
        # Company equities increase, Treasury purchases fall in both sources.
        self.etf.facts[10].value += 30
        self.etf.facts[12].value -= 30
        for month in self.tic.flows[1:4]:
            month.categories[1].netPurchases -= 40
            month.categories[4].netPurchases += 40
        self.batch = SimpleNamespace(store=None, get=lambda _, key, now: (None, SimpleNamespace(
            state="ok", batch=getattr(self, key), fetchedAt=NOW)))

    def test_period_alignment_and_direction_only(self):
        p = packet_for(self.batch, NOW)
        self.assertEqual(len(p.facts), 20)
        self.assertEqual(direction(p.facts), 1)
        self.assertEqual([r.value for r in p.facts[:4]], [350, 50, 60, 0])
        self.assertEqual([r.value for r in p.facts[10:14]], [280, 70, -60, 120])
        self.assertFalse(any(f.date.month == 10 for f in p.facts))
        self.assertEqual(signal(p, NOW).level, "priority")
        self.assertIsNone(signal(p, NOW + timedelta(days=46)))
        self.assertNotIn("https:", p.prompt())
        self.tic.historicalImport = True
        self.assertIsNone(packet_for(self.batch, NOW))

    def test_no_gap_or_weak_unilateral_signal_and_no_unaudited_totals(self):
        missing = self.tic.flows[:2] + self.tic.flows[3:]
        self.assertFalse(rotation_facts(self.etf.facts, missing, NOW))
        original = packet_for(self.batch, NOW)
        for index, field, value in [(2, "value", 10), (8, "value", 27), (15, "basis", "account"),
                                    (1, "label", "personal"), (0, "url", "https://example.org")]:
            packet = original.model_copy(deep=True)
            setattr(packet.facts[index], field, value)
            self.assertIsNotNone(packet.evidence_issue(NOW))
        self.etf.facts[10].value = 51
        self.etf.facts[12].value += 19
        self.assertIsNone(signal(packet_for(self.batch, NOW), NOW))

    def test_citations_cover_both_sources_and_quarters(self):
        p = packet_for(self.batch, NOW)
        payload = result()
        with self.assertRaises(ClaudeError):
            _parse(payload, p, "a"*32, NOW)
        payload["structured_output"]["observation"]["refs"] = ["E1", "E3", "E11", "E13"]
        _parse(payload, p, "a"*32, NOW)

    def test_partial_tic_observations_and_stress_are_separate_from_quarterly_verdict(self):
        from backend.research_rotation import monthly, scenario_packet, valid_scenarios
        from backend.research_radar_assessment import assess
        lead = signal(packet_for(self.batch, NOW), NOW)
        check, = monthly(lead, self.batch, NOW, NOW)
        self.assertEqual((check.kind, check.outcome, check.through.day), ("rotationMonth1", "mixed", 31))
        self.assertIn("预警时已知", check.title)
        self.assertIsNone(assess(SimpleNamespace(checks=[check], result=None), NOW))
        scenario = scenario_packet(lead, self.batch, NOW)
        self.assertEqual([f.value for f in scenario.facts], [-20, 80, 40, -40])
        self.assertTrue(valid_scenarios(lead.packet, scenario.facts))
        scenario.facts[1].value += 1
        self.assertFalse(valid_scenarios(lead.packet, scenario.facts))
        extra = self.tic.flows[0].model_copy(deep=True)
        extra.month = extra.month.replace(month=11)
        self.tic.flows.insert(0, extra)
        check, = monthly(lead, self.batch, NOW-timedelta(seconds=1), NOW)
        self.assertEqual(check.kind, "rotationMonth2")
        self.assertIn("预警后入库", check.title)
        self.assertEqual([r.value for r in scenario_packet(lead, self.batch, NOW).facts], [-40, 100, 80, -80])
        self.tic.flows[2].categories[1].netPurchases -= 1
        self.tic.flows[2].categories[4].netPurchases += 1
        self.assertIsNone(scenario_packet(lead, self.batch, NOW))
        self.assertFalse(list(monthly(lead, self.batch, NOW, NOW)))

    def test_scenario_mcp_requires_observation_and_prior_total_for_estimate(self):
        from backend.research_agent import Investigation
        from backend.research_rotation import scenario_packet
        from backend.research_radar_store import acquire
        from backend.research_store import ResearchStore
        from backend.tests.test_research_claude import FACT, PACKET
        lead = signal(packet_for(self.batch, NOW), NOW)
        plan = scenario_packet(lead, self.batch, NOW)
        store = ResearchStore(None)
        self.addCleanup(store.close)
        tool = Investigation(store, acquire(store, NOW), lambda: NOW, lead.packet,
                             {"ticPace": plan, "curve": PACKET.model_copy(update={"facts": [FACT]})})
        self.assertEqual(tool.exchange("evidence", "ticPace"), {"status": "not_available"})
        self.assertEqual(tool.exchange("sensitivity", "ticPace")["watchable"], [])
        self.assertEqual(tool.exchange("evidence", "curve")["watchable"], ["X5"])
        payload = result(num_turns=4)
        payload["structured_output"].update(comparison={"text": "持平门槛为试算。", "refs": ["E3", "X1", "X2", "X5"]},
                                            verdict="unresolved", watchRef="X5", trigger="increase")
        tool.finish(payload)
        payload["structured_output"]["comparison"]["refs"].remove("X1")
        with self.assertRaises(ClaudeError):
            tool.finish(payload)

    def test_rates_frozen_before_open_do_not_claim_earlier_moves(self):
        from backend.research_rotation_rates import read_basis, review
        from backend.research_store import ResearchStore
        from backend.tests.test_research_real_rates import RATES, TIPS
        lead = signal(packet_for(self.batch, NOW), NOW)
        views = {}
        batch = SimpleNamespace(store=None, get=lambda _, key, now: (None, views[key]))
        def fill(n, stamp):
            def dated(series):
                return [p.model_copy(update={"sessionDate": lead.observedAt.date() + timedelta(days=i)})
                        for i, p in enumerate(series[:n])]
            for name in ("treasury", "tips"):
                data = SimpleNamespace(rates=dated(RATES), tips=dated(TIPS),
                                       historicalImport=False, historicalExtract=False)
                views[name] = SimpleNamespace(batch=data, state="ok", fetchedAt=stamp)
        store = ResearchStore()
        self.addCleanup(store.close)
        later = NOW + timedelta(days=8)
        with store.connect() as db:
            fill(9, later)
            self.assertFalse(list(review(db, batch, lead, NOW, later)))
            self.assertIsNone(read_basis(db, lead, NOW, later))
            fill(9, NOW)
            self.assertFalse(list(review(db, batch, lead, NOW, NOW)))
            basis = read_basis(db, lead, NOW, NOW)
            self.assertEqual(basis.rows[-1].sessionDate, NOW.date())
            fill(14, later)
            check, = review(db, batch, lead, NOW, later)
            self.assertEqual((check.kind, check.outcome), ("rotation5", "challenge"))
            self.assertIn("-5.0 bp", check.text)
            views["tips"].batch.tips[8].realPct += .5
            self.assertEqual(next(review(db, batch, lead, NOW, later)).outcome, "mixed")
            self.assertEqual(read_basis(db, lead, NOW, later), basis)
            del views["tips"].batch.tips[10]
            self.assertFalse(list(review(db, batch, lead, NOW, later)))

    def test_next_quarter_and_base_revision(self):
        from datetime import date
        from unittest.mock import patch
        from backend.research_rotation import _group, follow
        p = packet_for(self.batch, NOW)
        lead = signal(p, NOW)
        later = NOW + timedelta(days=90)
        next_block = _group(date(2026, 12, 31), later.date(), [450., 25., 40., -20., 40., -20., 40., -20.])
        base = [f.model_copy(update={"filed": later.date()}) if f.filed else f for f in p.facts[:10]]
        new = p.model_copy(update={"facts": next_block + base})
        self.assertIsNone(new.evidence_issue(later))
        with patch("backend.research_rotation.packet_for", return_value=new):
            self.assertEqual(next(follow(lead, self.batch, later)).outcome, "support")
            base[0].value += 1
            self.assertEqual(next(follow(lead, self.batch, later)).outcome, "mixed")
