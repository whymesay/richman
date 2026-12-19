from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from backend.research_radar_activity import activity, forecast
from backend.research_radar_feeds import NAMES, SourceStatus
from backend.research_radar_store import acquire, policy, release
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import NOW, HOUR


def feed(key, due):
    return SourceStatus(key=key, name=NAMES[key], group="public", state="ok",
                        checkedAt=NOW-HOUR, fetchedAt=NOW-HOUR, dueAt=due, items=2)


class RadarActivityTest(TestCase):
    def setUp(self):
        self.store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3")
        self.addCleanup(self.store.close)
        self.db = self.enterContext(self.store.connect())
        self.settings = policy(self.db)
        self.grid = feed("grid", NOW + 2 * HOUR)
        self.cloud = feed("cloud", NOW + HOUR)

    def test_read_only_projection_honors_reserves_and_delays(self):
        def project(remaining=16, running=False, **settings):
            return forecast(self.db, NOW, remaining, [self.grid, self.cloud],
                            self.settings.model_copy(update=settings), running)
        before = self.db.total_changes
        self.assertEqual(project(), ("waiting", NAMES["cloud"], NOW+HOUR))
        self.assertEqual(project(1), ("waiting", NAMES["cloud"], NOW+HOUR))
        self.assertEqual(project(0), ("limit", None, NOW+3*HOUR))
        self.assertEqual(project(dailyRequests=0), ("cache", None, None))
        self.assertEqual(project(running=True), ("running", None, None))
        self.assertEqual(project(paused=True), ("paused", None, None))
        self.cloud.dueAt = NOW
        self.assertEqual(project(), ("ready", NAMES["cloud"], NOW))
        self.grid.dueAt = self.cloud.dueAt = NOW + 3 * HOUR
        self.assertEqual(project(), ("tomorrow", None, NOW+3*HOUR))
        self.assertEqual(before, self.db.total_changes)

    def test_wait_for_budget_release_even_when_due(self):
        at = NOW.replace(hour=0)
        self.db.execute("INSERT INTO radar_debit(id,day,kind,source) VALUES('1',?,'data','cloud')",
                        (at.date().isoformat(),))
        grid = feed("grid", NOW+4*HOUR)
        cloud = feed("cloud", at)
        self.assertEqual(forecast(self.db, at, 1, [grid, cloud], self.settings, False),
                         ("waiting", NAMES["cloud"], NOW))

    def test_only_owner_logs_once_and_recent_work_survives_idle_ticks(self):
        at = NOW - 25*HOUR
        expired = acquire(self.store, at)
        current = acquire(self.store, at + HOUR)
        release(self.store, at + HOUR, expired, "screen")
        self.assertEqual(self.db.execute("SELECT count(*) FROM radar_scan").fetchone()[0], 0)
        release(self.store, at + HOUR, current, "screen")
        for minutes in [61, 60, 50, 40, 30, 20, 10, 5, 0]:
            t = NOW - timedelta(minutes=minutes)
            token = acquire(self.store, t)
            release(self.store, t, token, "refresh" if minutes == 50 else None,
                    model="failed" if minutes == 10 else "cached" if minutes else None)
            release(self.store, t, token, "screen")
        log = activity(self.db, NOW, 0, [], self.settings, False)
        self.assertEqual(log.since, NOW-timedelta(minutes=61))
        self.assertEqual((log.scans, log.lastHour, log.issues), (9, 7, 2))
        self.assertEqual(len(log.recent), 6)
        self.assertEqual(log.recent[0].completed, NOW-timedelta(minutes=5))
        self.assertEqual(log.recent[1].model, "failed")
        self.assertEqual(self.db.execute("SELECT count(*) FROM radar_scan").fetchone()[0], 9)
