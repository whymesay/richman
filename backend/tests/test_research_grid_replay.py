from datetime import timedelta
import json
import os
from pathlib import Path
import unittest

from backend.research_grid import parse_grid
from backend.research_grid_replay import parse_dom, read_hours, read_replay, regional_check, replay, retain_hours
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import series, HOUR, NOW


class ReplayTest(unittest.TestCase):
    def test_walkforward_does_not_use_subsequent_data_to_trigger(self):
        grid = series(hours=10)
        first = replay(grid, {}, NOW - HOUR * 4)
        full = replay(grid, {}, NOW)
        self.assertEqual(len(full.episodes), 1)
        self.assertLess(first.triggeredHours, full.triggeredHours)
        self.assertEqual(first.episodes[0].startAt, full.episodes[0].startAt)
        self.assertEqual(full.episodes[0].nextDay, "pending")
        for i in range(1, 25):
            grid[NOW + i * HOUR] = {"D": 100000, "DF": 100000}
        self.assertEqual(replay(grid, {}, NOW), full)
        after = replay(grid, {}, NOW + HOUR * 24)
        self.assertEqual(after.episodes[0].nextDay, "normal")

    def test_no_pairing_across_gaps_or_proxy_attribution(self):
        grid = series(hours=18)
        dom = {t: 20000 for t in grid}
        self.assertEqual(regional_check(grid, dom, NOW, "low").state, "unclear")
        for i in range(6):
            dom[NOW - HOUR * i] = 16000
        check = regional_check(grid, dom, NOW, "low")
        self.assertEqual((check.state, check.domPct, check.restPct), ("concentrated", -20.0, -6.25))
        self.assertEqual(check.paired.changes(), (-24000, -30000, -54000))
        self.assertEqual(check.paired.current.through, NOW)
        # An observation with a different mix changes the matched mean but not the median.
        other = check.paired.weeks[0].through
        for i in range(6):
            dom[other - i * HOUR] = 36000
        second = regional_check(grid, dom, NOW, "low")
        a, b, total = second.paired.changes()
        self.assertLess(a, -24000)
        self.assertEqual(a + b, total)
        self.assertEqual(total, -54000)
        self.assertEqual(check.domPct, second.domPct)
        dom[NOW] = 150000
        self.assertIsNone(regional_check(grid, dom, NOW, "low"))
        del grid[NOW - HOUR * 10]
        report = replay(grid, {}, NOW)
        self.assertGreaterEqual(report.missingHours, 6)
        self.assertEqual(len(report.episodes), 2)
        self.assertTrue(all(e.regional is None for e in report.episodes))

    def test_repeated_hour_omission_keeps_the_peer_set_and_revisions_are_separate(self):
        from backend.research_grid import load_signal
        from backend.research_grid_quality import quality
        store = ResearchStore()
        self.addCleanup(store.close)
        grid = series(6, -12)
        for i in range(1, 6):
            grid[NOW - i*HOUR]["D"] += i - 1
        del grid[NOW]["DF"]
        # A missing hour in one week's peer does not become usable in the trial.
        del grid[NOW - timedelta(weeks=1)]
        with store.connect() as db:
            retain_hours(db, NOW, grid=grid)
            first = quality(db, load_signal(grid, NOW), NOW)
            self.assertEqual((first.changed, first.retained.hours, first.retained.weeks), (0, 5, 3))
            self.assertEqual(first.rows[-1].actual, 88000)
            self.assertTrue(first.rows[-1].repeated)
            grid[NOW].update(D=87000, DF=99000)
            retain_hours(db, NOW + HOUR, grid=grid)
            retain_hours(db, NOW + 2*HOUR, grid=grid)
            after = quality(db, load_signal(grid, NOW), NOW + 2*HOUR)
            self.assertIsNone(after.retained)
            self.assertEqual(after.changed, 2)
            self.assertEqual([(s.series, s.previous, s.latest) for s in after.recent],
                             [("D", 88000, 87000), ("DF", None, 99000)])
            self.assertEqual(quality(db, load_signal(grid, NOW), NOW + 26*HOUR).changed, 0)

    def test_history_refresh_clears_hours_removed_from_the_new_vintage(self):
        grid = series()
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            retain_hours(db, NOW, grid=grid)
            retain_hours(db, NOW, dom={t: 15000 for t in grid})
            self.assertEqual(read_replay(db, NOW).regionalThrough, NOW)
            del grid[NOW - HOUR]
            retain_hours(db, NOW, grid=grid)
            left, area = read_hours(db, NOW)
            self.assertNotIn(NOW - HOUR, left)
            self.assertIn(NOW - HOUR, area)
            self.assertIsNone(read_replay(db, NOW - HOUR))

    def test_reopen_legacy_replay_without_retroactive_weekly_pairs(self):
        grid = series(hours=10)
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            retain_hours(db, NOW, grid=grid, dom={t: 15000 for t in grid})
            legacy = read_replay(db, NOW).model_dump(mode="json")
            self.assertTrue(legacy["episodes"][0]["regional"].pop("paired"))
            db.execute("UPDATE radar_replay SET result=?", (json.dumps(legacy),))
            self.assertIsNone(read_replay(db, NOW).episodes[0].regional.paired)

    def test_wrong_zone_unit_or_duplicates(self):
        row = dict(parent="PJM", subba="DOM", period="2026-12-18T18", value="18500",
                   **{"value-units": "megawatthours"})
        for field, value in [("parent", "NYIS"), ("subba", "X"), ("value", 0), ("value", "19000"),
                             ("value-units", "kilowatthours")]:
            payload = {"response": {"data": [row, {**row, field: value}]}}
            with self.assertRaises(ValueError):
                parse_dom(json.dumps(payload).encode(), NOW)

    @unittest.skipUnless(os.getenv("RICHMAN_TEST_EIA_GRID") and os.getenv("RICHMAN_TEST_EIA_DOM"),
                         "optional saved EIA-930 extracts")
    def test_real_regions(self):
        main = parse_grid(Path(os.environ["RICHMAN_TEST_EIA_GRID"]).read_bytes())
        now = max(main)
        area = parse_dom(Path(os.environ["RICHMAN_TEST_EIA_DOM"]).read_bytes(), now)
        study = replay(main, area, now)
        self.assertGreater(study.validHours, 250)
        self.assertEqual(study.triggeredHours, sum(e.hours for e in study.episodes))
        self.assertLessEqual(study.regionalThrough, study.through)
