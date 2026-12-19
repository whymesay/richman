from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend.research_agent import _slim, compute_cash
from backend.research_claude import Packet
from backend.research_grid import load_signal
from backend.research_radar_power import capture, follow, read_baseline
from backend.research_radar_signals import electricity
from backend.research_store import ResearchStore
from backend.tests.test_research_capex import NOW, raw
from backend.tests.test_research_grid import series


class PowerTransmissionTest(TestCase):
    def setUp(self):
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.lead = electricity(load_signal(series(24, -12, NOW), NOW))
        self.facts = raw()
        self.view = SimpleNamespace(batch=SimpleNamespace(historicalImport=False, historicalExtract=False),
                                    fetchedAt=NOW - timedelta(hours=3))
        self.batch = SimpleNamespace(store=self.store, get=lambda *_: (None, self.view))
        self.enterContext(patch("backend.research_agent.snapshot", side_effect=self.cash))

    def cash(self, store, batch, topic, now):
        sym = topic.split(".")[0]
        return Packet(subject="XNAS:" + sym, focus="cash", demo=False, facts=self.facts[sym])

    def test_only_verified_cash_rows_become_context(self):
        packet = compute_cash(self.store, self.batch, NOW)
        slim = _slim(packet, "computeCash")
        self.assertEqual(len(slim), 9)
        self.assertEqual(slim[0].value, 140)
        self.assertEqual(len({f.source for f in slim}), 3)
        self.assertIsNone(compute_cash(self.store, self.batch, NOW + timedelta(days=100)))
        self.facts["NVDA"][0].value = 0
        self.assertIsNone(compute_cash(self.store, self.batch, NOW))

    def test_earlier_release_only_and_follow_disclosures_independently(self):
        later = NOW + timedelta(days=91)
        with self.store.connect() as db:
            origin = self.view.fetchedAt
            self.view.fetchedAt = NOW + timedelta(minutes=1)
            self.assertIsNone(capture(db, self.batch, self.lead, NOW, NOW + timedelta(hours=1)))
            self.view.fetchedAt = origin
            saved = capture(db, self.batch, self.lead, NOW, NOW)
            self.assertEqual(saved.lastRetrievedAt, origin)
            self.view.fetchedAt = later
            for rows in self.facts.values():
                for f in rows:
                    f.date += timedelta(days=91)
                    f.start += timedelta(days=91)
                    f.filed += timedelta(days=91)
            self.facts["MU"][0].value = 130e6
            self.assertEqual(read_baseline(db, self.lead, NOW, later), saved)
            self.assertIsNone(read_baseline(db, self.lead, NOW, NOW - timedelta(hours=1)))
        with patch("backend.research_radar_power.public_packet",
                   side_effect=lambda s, t, n, b: ("ok", self.cash(s, b, t, n))):
            received = {(self.lead.key(), "powerNVDA"), (self.lead.key(), "powerMSFT")}
            item, = follow(self.lead, saved, self.batch, later, received)
            self.assertEqual((item.kind, item.outcome), ("powerMU", "mixed"))
            self.assertIn("同向", item.title)
            self.assertIn("+30.00%", item.text)
            self.view.batch.historicalImport = True
            self.assertEqual(list(follow(self.lead, saved, self.batch, later, set())), [])
