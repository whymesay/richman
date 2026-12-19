from datetime import datetime, UTC, timedelta
import unittest

from backend.research_agent import collect, Investigation
from backend.research_funding import RateBand, parse_funding
from backend.research_radar import _merge
from backend.research_radar_feeds import _store, Digest
from backend.research_radar_followup import record_followups, followups
from backend.research_radar_signals import screen, funding_lead
from backend.research_radar_store import inbox_rows, acquire, release
from backend.research_radar_tracking import tracking
from backend.research_sofr_tail import early, prior_packet
from backend.research_store import ResearchStore
from backend.tests.test_research_funding import sample, DAY

NOW = datetime(2026, 12, 18, 15, tzinfo=UTC)


def window(now=NOW, widths=(10, 11), spreads=(2, 2)):
    rates = sample(list(spreads), now.date())
    gaps = [5] * (len(rates) - len(widths)) + list(widths)
    bands = {d: RateBand(p1=r - .04, p25=r - .02, p75=r + .02, p99=round(r + g / 100, 2),
                         volumeBillions=3000) for (d, r), g in zip(rates.items(), gaps)}
    return parse_funding(rates, dict.fromkeys(rates, 4.15), now.date(), bands=bands)


class EarlyFunding(unittest.TestCase):
    def test_both_baselines_and_no_headline_first(self):
        self.assertEqual(early(window()).level, "watch")
        self.assertIsNone(early(window(widths=(10, 9))))
        self.assertIsNone(early(window(widths=(20,))))
        self.assertIsNone(early(window(widths=(11,) * 25)))
        self.assertIsNone(early(window(spreads=(12, 3))))
        self.assertIsNone(early(window(spreads=(3, 11))))
        data = window()
        data.points[0].band = None
        self.assertIsNone(early(data))
        data = window()
        data.state = "stale"
        self.assertIsNone(early(data))

    def setUp(self):
        self.store = ResearchStore()
        self.addCleanup(self.store.close)

    def scan(self, db, now, data):
        _store(db, "funding", now, "ok", timedelta(days=1), Digest(funding=data))
        leads, ends, batch = screen(self.store, db, now)
        _merge(db, leads, ends, now)
        record_followups(db, batch, now)
        return batch

    def test_early_inbox_and_independent_pinned_checks_and_mcp(self):
        key = early(window()).key()
        later = NOW + timedelta(days=4)
        newest = window(later, (10, 11, 5, 5), (10, 11))
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.scan(db, NOW, window())
            self.assertEqual(next(iter(inbox_rows(db, NOW)))[5], 1)
            self.assertEqual(db.execute("SELECT model_state FROM radar_event WHERE id=?", (key,)).fetchone()[0], "local")
            self.assertIsNone(prior_packet(db, DAY - timedelta(days=1), NOW))
            self.scan(db, NOW + timedelta(days=1), window(NOW + timedelta(days=1), (10, 11, 5), (10,)))
            self.assertEqual(followups(db, key), [])
            batch = self.scan(db, later, newest)
            events = {item.kind: item.outcome for item in followups(db, key)}
            self.assertEqual(events, {"sofrTail": "challenge", "funding": "support"})
            track = next(item for item in tracking(db, later).items if item.id == key)
            self.assertTrue(track.closed)
            self.assertEqual({t.kind: t.state for t in track.steps}, events)
            lead = funding_lead(newest)
            catalog = collect(self.store, batch, "funding", later, lead=lead)
            self.assertIsNone(prior_packet(db, DAY + timedelta(days=8), later + timedelta(days=7)))
            self.scan(db, later, window(later, (10, 11, 13, 13)))
            self.assertEqual({item.kind: item.outcome for item in followups(db, key)}, events)
        token = acquire(self.store, later)
        self.addCleanup(release, self.store, later, token)
        case = Investigation(self.store, token, lambda: later, lead.packet, catalog)
        snap = case.exchange("evidence", "sofrOrigin")
        self.assertEqual(snap["watchable"], [])
        self.assertEqual([row["value"] for row in snap["facts"]], [11, 10, 2, 10])
        self.assertIn("sofrOrigin", case.prompt)
        self.assertNotIn(key, case.prompt)

    def test_missing_first_band_does_not_substitute_third_day(self):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.scan(db, NOW, window())
            when = NOW + timedelta(days=5)
            data = window(when, (10, 11, 10, 12, 13), (4, 11, 10))
            data.points[-3].band = None
            self.scan(db, when, data)
            self.assertEqual([(f.kind, f.outcome) for f in followups(db, early(window()).key())], [("funding", "mixed")])
