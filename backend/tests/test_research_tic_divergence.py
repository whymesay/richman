from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import TestCase

from backend.research_claude import ClaudeError, _parse
from backend.research_public import international_flows
from backend.research_radar import _merge
from backend.research_store import ResearchStore
from backend.research_tic import SEGMENTS, TicSegment
from backend.research_tic_divergence import detect, follow, screen, snapshot, valid, validate_month
from backend.tests.test_research_claude import result
from backend.tests.test_research_tic import table

NOW = datetime(2026, 12, 19, tzinfo=UTC)
LATER = datetime(2027, 2, 23, tzinfo=UTC)


def batch(last, stamp):
    data = international_flows(table([f"2026-{m:02}" for m in range(last, 3, -1)]), stamp.date())
    for row in data.flows:
        sector = TicSegment(code="99990", name=SEGMENTS["99990"][1],
                            categories=[c.model_copy() for c in row.categories])
        row.segments = [sector]
        for group, net in [(row, 5000), (sector, 12000 if row.month.month >= 7 else 1000)]:
            group.categories[0].netPurchases = group.categories[4].netPurchases = net
    return SimpleNamespace(store=None, data=data, get=lambda *_: (None, SimpleNamespace(
        state="ok", batch=data, fetchedAt=stamp)))


class DivergenceTest(TestCase):
    def setUp(self):
        self.cache = batch(10, NOW)
        self.lead = detect(self.cache, NOW)

    def test_exact_two_quarters_with_separate_monthly_remainder(self):
        packet = self.lead.packet
        self.assertIsNone(packet.evidence_issue(NOW))
        self.assertEqual([v.value for v in packet.facts[:3]], [15000, 36000, -21000])
        self.assertEqual(packet.facts[0].date.isoformat(), "2026-09-30")
        self.assertNotIn("https:", packet.prompt())
        latest = snapshot(self.cache, NOW).facts[:6]
        self.assertEqual(latest[2].value, -7000)
        self.assertEqual(latest[2].date.month, 10)
        self.assertTrue(validate_month(latest))
        latest[2].value += 1
        self.assertFalse(validate_month(latest))
        payload = result()
        with self.assertRaises(ClaudeError):
            _parse(payload, packet, "1"*32, NOW)
        payload["structured_output"]["observation"]["refs"] = ["E1", "E2", "E3", "E7", "E8", "E9"]
        _parse(payload, packet, "1"*32, NOW)
        for i in (0, 1, 3, 9, 13, 30):
            changed = [x.model_copy() for x in packet.facts]
            changed[i].value += 1
            self.assertFalse(valid(changed))

    def test_incomplete_sector_and_import_do_not_become_zero(self):
        self.cache.data.historicalImport = True
        self.assertIsNone(detect(self.cache, NOW))
        self.cache.data.historicalImport = False
        self.cache.data.flows[3].segments.clear()
        self.assertIsNone(detect(self.cache, NOW))

    def test_revision_does_not_trigger_second_payment(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            _merge(db, [self.lead], {}, NOW)
            leads, ends = [], {}
            categories = self.cache.data.flows[2].segments[0].categories
            categories[0].netPurchases += 1
            categories[4].netPurchases += 1
            screen(db, self.cache, NOW, leads, ends)
            self.assertFalse(leads)
            self.assertEqual(ends, {"ticDivergence": "revised"})

    def test_never_mix_overlapping_quarters_or_revisions(self):
        following = batch(12, LATER)
        self.assertIsNone(follow(self.lead, self.cache, NOW, NOW))
        self.assertEqual(follow(self.lead, following, NOW, LATER).outcome, "support")
        for row in following.data.flows[:3]:
            for idx in (0, 4):
                row.segments[0].categories[idx].netPurchases = 1000
        self.assertEqual(follow(self.lead, following, NOW, LATER).outcome, "challenge")
        for idx in (0, 4):
            following.data.flows[6].segments[0].categories[idx].netPurchases += 1
        self.assertIsNone(follow(self.lead, following, NOW, LATER))
