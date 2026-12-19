from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
import os
from unittest import TestCase
from unittest.mock import patch

from backend.research_grid import HOUR, load_signal
from backend.research_public import download_range
from backend.research_radar_calendar import _scheduled, _WINDOWS
from backend.market import NEW_YORK
from backend.research_radar_feeds import Digest, INTERVAL, _store, next_source, request_plan
from backend.research_radar_store import policy, update_policy
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import series

START = datetime(2026, 12, 19, tzinfo=UTC)


def simulate(db, days=35):
    """Fifteen-minute virtual clock, maximum cost per source. No HTTP, CLI or private store."""
    costs = Counter()
    arrivals = defaultdict(list)
    slots = Counter()
    for i in range(days * 24 * 4):
        now = START + timedelta(minutes=15*i)
        key = next_source(db, now, "auto")
        if not key:
            continue
        _store(db, key, now, "ok", INTERVAL[key], Digest())
        cost = download_range(key)[1]
        arrivals[key].append(now)
        if key != "grid":
            slots[now.hour // 4] += cost
        costs[now.date()] += cost
        for j in range(cost):
            db.execute("INSERT INTO radar_debit(id,day,kind,source) VALUES(?,?,'data',?)",
                       (f"{i}/{j}", now.date().isoformat(), key))
    return costs, arrivals, slots


class PlanTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("backend.research_radar_feeds.ready", return_value=True))
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            update_policy(store, policy(db))
        self.db = self.enterContext(store.connect())
        self.db.execute("UPDATE radar_control SET token='auto',lease_until='2099-01-01' WHERE id=1")

    def test_five_weeks_bounded_including_month_rollover(self):
        costs, visits, slots = simulate(self.db)
        self.assertEqual(len(costs), 35)
        self.assertLessEqual(max(costs.values()), 16)
        self.assertEqual(set(visits), set(INTERVAL) - {"weather", "chips", "dom"})
        self.assertLessEqual(len(visits["grid"]), 35 * 2)
        for name in set(INTERVAL) - {"weather", "chips", "dom"}:
            self.assertGreaterEqual(len(visits[name]), 2, name)
        for key in ("h41", "cftc"):
            for offset in range(3, 34):
                day = (START + timedelta(days=offset)).date()
                if _scheduled(key, day):
                    window = datetime.combine(day, _WINDOWS[key][0], NEW_YORK)
                    self.assertTrue(any(window <= t <= window + HOUR for t in visits[key]), (key, window))
        self.assertEqual(set(slots), set(range(6)))
        self.assertLess(slots[0], sum(slots.values()) / 2)
        self.assertFalse(self.db.execute("SELECT 1 FROM claude_research_call").fetchone())

    def test_capacity_held_back_late_in_the_day_and_no_overdrafts(self):
        for remaining in range(25):
            with self.subTest(remaining=remaining):
                early = request_plan(self.db, START, remaining)
                self.assertEqual((early.flexibleLeft, early.gridReserved), (remaining, 0))
                self.assertLessEqual(early.released, 3)
                self.assertLessEqual(early.released, early.flexibleLeft)
                self.assertEqual(early.nextRelease is None, early.flexibleLeft == early.released)
                late = request_plan(self.db, START + HOUR * 22, remaining)
                self.assertEqual(late.released, remaining)
                self.assertIsNone(late.nextRelease)

    def test_industry_alert_cannot_borrow_unreleased_slots(self):
        for i in range(3):
            self.db.execute("INSERT INTO radar_debit(id,day,kind,source) VALUES(?,?,'data','fed')",
                            (str(i), START.date().isoformat()))
        _store(self.db, "grid", START, "ok", HOUR*4, Digest(grid=load_signal(series(0,end=START), START)))
        self.assertIsNone(next_source(self.db, START, "auto"))
        _store(self.db, "grid", START, "ok", HOUR*4, Digest(grid=load_signal(series(3,end=START), START)))
        self.assertIsNone(next_source(self.db, START, "auto"))
        self.db.execute("UPDATE radar_control SET requests=8")
        self.assertIsNone(next_source(self.db, START, "auto"))
        self.db.execute("UPDATE radar_control SET requests=16,paused=1")
        self.assertIsNone(next_source(self.db, START, "auto"))
