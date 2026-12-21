from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import unittest

from backend.research_agent_models import Assessment, ClaudeReading
from backend.research_claude import ClaudeError, Packet, _validate_citations
from backend.research_grid import HOUR, SUBJECT, grid_facts, interval_signals, load_signal, parse_grid

NOW = datetime(2026, 12, 18, 21, tzinfo=UTC)


def series(hours=6, delta=-9, end=NOW):
    return {end - i * HOUR: {"D": 100000 + (delta * 1000 if i < hours else 0), "DF": 100000}
            for i in range(31 * 24)}


class GridTests(unittest.TestCase):
    def test_cached_load_requires_consistent_grade_windows_and_pairs(self):
        signal = load_signal(series(), NOW)
        for invalid in [
            {"windows": []}, {"windows": signal.windows[::-1]}, {"state": "normal"},
            {"through": NOW + timedelta(minutes=30)}, {"direction": "high"},
            {"sourceUrl": "https://example.com/"},
        ]:
            with self.assertRaises(ValueError):
                type(signal).model_validate({**signal.model_dump(), **invalid})
        for field, value in [("baselinePct", None), ("alignedHours", 0), ("hours", 4),
                             ("surprisePct", 0), ("forecastMWh", 0), ("weeks", 8)]:
            damaged = signal.model_dump()
            damaged["windows"][0][field] = value
            with self.assertRaises(ValueError):
                type(signal).model_validate(damaged)

    def test_early_sustained_and_recovered(self):
        for delta, direction in [(-8, "low"), (8, "high")]:
            for hours, state in [(1, "normal"), (3, "watch"), (6, "persistent")]:
                result = load_signal(series(hours, delta), NOW)
                self.assertEqual(result.state, state)
                if hours >= 3:
                    self.assertEqual(result.direction, direction)
        grid = series()
        for i in range(1, 4):
            grid[NOW + HOUR * i] = {"DF": 100000, "D": 100000}
        self.assertEqual(load_signal(grid, NOW + HOUR * 3).state, "normal")

    def test_expired_between_two_downloads_never_promotes_a_gap(self):
        grid = series(0)
        for i in range(1, 7):
            grid[NOW - i * HOUR]["D"] = 88000
        current = load_signal(grid, NOW)
        self.assertEqual(current.state, "normal")
        before = load_signal(grid, NOW - 8 * HOUR)
        captured = interval_signals(grid, before, current)
        self.assertEqual([(s.through, s.state) for s in captured], [(NOW - 2 * HOUR, "persistent")])
        self.assertEqual(interval_signals(grid, load_signal(grid, NOW - 13 * HOUR), current), [])
        self.assertEqual(interval_signals(grid, load_signal(grid, NOW - 3 * HOUR), current), [])
        self.assertEqual(interval_signals(grid, before, load_signal(grid, NOW - HOUR)), [])
        del grid[NOW - 4 * HOUR]
        self.assertEqual(interval_signals(grid, before, load_signal(grid, NOW)), [])

    def test_clock_and_missing_data_never_fill_with_zero(self):
        grid = series()
        grid[NOW + HOUR] = {"D": 12, "DF": 100000}
        self.assertEqual(load_signal(grid, NOW).through, NOW)
        grid.pop(NOW + HOUR)
        self.assertEqual(load_signal(grid, NOW + 6 * HOUR).state, "stale")
        grid[NOW].pop("DF")
        self.assertEqual(load_signal(grid, NOW).state, "incomplete")
        grid = series()
        for i in [1, 2]:
            del grid[NOW - timedelta(weeks=i)]
        self.assertEqual(load_signal(grid, NOW).state, "incomplete")
        with self.assertRaises(ValueError):
            load_signal({NOW: {"DF": 100000}}, NOW)

    def test_baseline_and_dispersion_filter_recurring_bias(self):
        self.assertEqual(load_signal(series(31 * 24), NOW).state, "normal")
        grid = series()
        for i in range(1, 5):
            for h in range(6):
                grid[NOW - timedelta(weeks=i, hours=h)]["D"] += 6000 * (-1) ** i
        self.assertEqual(load_signal(grid, NOW).state, "normal")
        grid = series(hours=0)
        for h in range(6):
            grid[NOW - h * HOUR] = {"D": 70000, "DF": 70000}
        self.assertEqual(load_signal(grid, NOW).state, "normal")

    def test_local_clock_across_dst(self):
        end = datetime(2026, 3, 10, 20, tzinfo=UTC)
        grid = series(end=end)
        for i in range(1, 5):
            grid[end - timedelta(weeks=i) + HOUR]["D"] = 130000
        window = load_signal(grid, end).windows[0]
        self.assertEqual(window.sameWeekdayPct, -17.273)

    def test_units_zone_conflicts_and_invalid_data(self):
        row = dict(period="2026-12-18T21", respondent="PJM", type="D", value="101023",
                   **{"value-units": "megawatthours"})
        def parse(*rows):
            return parse_grid(json.dumps({"response": {"data": rows}}).encode())
        self.assertEqual(parse(row, row)[NOW]["D"], 101023)
        for key, value in (("respondent", "NYIS"), ("value-units", "MWh"), ("period", "2026-12-18T1"),
                           ("value", 0), ("value", "NaN"), ("value", 101024)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                parse(row, {**row, key: value})

    def test_numeric_allowlist_citations(self):
        packet = Packet(subject=SUBJECT, demo=False, focus="grid", purpose="radar",
                        facts=grid_facts(load_signal(series(), NOW)))
        self.assertIsNone(packet.evidence_issue(NOW))
        self.assertTrue(packet.evidence_issue(NOW - HOUR))
        self.assertNotIn("https", packet.prompt())
        claim = Assessment(text="假设", refs=["E9", "E10", "E12"])
        reading = ClaudeReading(observation=claim, nextCheck=claim, counterpoint=claim)
        _validate_citations(reading, packet)
        reading.observation.refs = ["E9", "E10"]
        with self.assertRaises(ClaudeError):
            _validate_citations(reading, packet)
        for key, value in [("label", "X"), ("source", "x"), ("url", "https://example.com"), ("value", 22222)]:
            invalid = packet.model_copy(deep=True)
            setattr(invalid.facts[1], key, value)
            self.assertTrue(invalid.evidence_issue(NOW))

    @unittest.skipUnless(os.getenv("RICHMAN_TEST_EIA_GRID"), "optional retained public EIA response")
    def test_offline_real_eia(self):
        grid = parse_grid(Path(os.environ["RICHMAN_TEST_EIA_GRID"]).read_bytes())
        end = max(k for k, row in grid.items() if "D" in row)
        result = load_signal(grid, end)
        self.assertEqual(len(result.windows), 3)
        self.assertGreaterEqual(min(w.weeks for w in result.windows), 3)
        self.assertTrue(grid_facts(result))
