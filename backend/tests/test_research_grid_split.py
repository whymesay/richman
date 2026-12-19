from datetime import UTC, datetime
from unittest import TestCase

from backend.research_grid import HOUR
from backend.research_grid_split import monitor
from backend.research_radar_followup import regional_followup
from backend.research_radar_signals import regional_lead

END = datetime(2026, 12, 18, 20, tzinfo=UTC)


def simulated(current=16000, rest=80000):
    grid, area = {}, {}
    for i in range(-745, 25):
        t = END + i * HOUR
        dom, other = (current, rest) if -5 <= i <= 6 else (20000, 80000)
        grid[t], area[t] = {"D": dom + other, "DF": 100000}, dom
    return grid, area


class RegionalSignalTest(TestCase):
    def test_local_drop_with_no_movement_elsewhere_and_fixed_later_periods(self):
        grid, area = simulated()
        start = monitor(grid, area, END)
        self.assertEqual((start.state, start.six.domPct, start.six.restPct), ("low", -20, 0))
        alert = regional_lead(start)
        self.assertIsNone(alert.packet)
        self.assertEqual(alert.level, "watch")
        self.assertFalse(list(regional_followup(alert, grid, area, END + 5 * HOUR)))
        checks = list(regional_followup(alert, grid, area, END + 48 * HOUR))
        self.assertEqual([x.outcome for x in checks], ["support", "challenge"])
        self.assertEqual([x.through for x in checks], [END + 6 * HOUR, END + 24 * HOUR])

    def test_broad_single_window_gap_and_delay(self):
        self.assertEqual(monitor(*simulated(16000, 64000), END).state, "flat")
        self.assertEqual(monitor(*simulated(24000), END).state, "high")
        grid, area = simulated()
        for i in range(3):
            t = END - i * HOUR
            area[t], grid[t]["D"] = 20000, 100000
        self.assertEqual(monitor(grid, area, END).state, "flat")
        del area[END - HOUR]
        self.assertIsNone(monitor(grid, area, END))
        grid, area = simulated()
        row = monitor(grid, {t: n for t, n in area.items() if t <= END}, END + 24 * HOUR)
        self.assertEqual(row.state, "stale")
        self.assertIsNone(regional_lead(row))
