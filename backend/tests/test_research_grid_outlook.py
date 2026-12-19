from csv import DictReader
from datetime import datetime, timedelta
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from backend.research_grid import HOUR, parse_grid
from backend.research_grid_outlook import block, outlooks
from backend.research_radar_followup import outlook_check
from backend.tests.test_research_grid import NOW, series


# Captured at 21 UTC. The first full future three-hour UTC block is 00–03.
END = NOW + 6 * HOUR


def data(forecast=86000, n=3):
    rows = series(0)
    rows.update({END + i * HOUR: {"DF": forecast} for i in range(-2, n - 2)})
    return rows


class OutlookTest(TestCase):
    def test_prediction_must_be_future_complete_and_locally_matched(self):
        rows = data()
        row, = outlooks(rows, NOW)
        self.assertEqual((row.forecastMWh, row.usualDemandMWh, row.direction), (258000, 300000, "low"))
        self.assertEqual(outlooks(rows, END - 3 * HOUR), [])
        rows[END]["D"] = 99000
        self.assertEqual(outlooks(rows, NOW), [])
        del rows[END]["D"]
        del rows[END - timedelta(weeks=2)]["D"]
        self.assertEqual(outlooks(rows, NOW)[0].weeks, 3)
        del rows[END - timedelta(weeks=3)]["DF"]
        self.assertEqual(outlooks(rows, NOW), [])
        self.assertEqual(outlooks(data(n=2), NOW), [])

    def test_thresholds_and_hour_agreement(self):
        rows = data(80000)
        rows[END]["DF"] = 100000
        self.assertEqual(outlooks(rows, NOW)[0].direction, "flat")
        self.assertEqual(outlooks(data(110000), NOW)[0].direction, "high")
        rows = data()
        for week, amount in enumerate([80000, 90000, 110000, 120000], 1):
            for t in block(END - timedelta(weeks=week)):
                rows[t]["DF"] = amount
        self.assertGreater(outlooks(rows, NOW)[0].thresholdPct, 50)
        self.assertEqual(outlooks(rows, NOW)[0].direction, "flat")

    def test_compare_actual_with_frozen_actual_peers_and_original_prediction(self):
        rows = data()
        for week in range(1, 5):
            for t in block(END - timedelta(weeks=week)):
                rows[t]["D"] = 120000
        row, = outlooks(rows, NOW)
        self.assertEqual(list(outlook_check(row, rows, END)), [])
        for t in block(END):
            rows[t] = {"DF": 150000, "D": 100000}
        self.assertEqual(list(outlook_check(row, rows, END - HOUR)), [])
        check, = outlook_check(row, rows, END)
        self.assertEqual(check.outcome, "support")
        self.assertIn("-16.67%", check.text)
        self.assertIn("+16.28%", check.text)
        for t in block(END):
            rows[t]["D"] = 120000
        self.assertEqual(list(outlook_check(row, rows, END))[0].outcome, "challenge")

    def test_two_separate_eia_captures_never_backfill_actuals_into_outlook(self):
        path = Path(__file__).resolve().parents[2] / "docs" / "pjm-20261219.csv"
        with path.open(newline="") as handle:
            rows = list(DictReader(handle))
        captured = datetime.fromisoformat(rows[0]["day_ahead_capture_utc"])
        verified = datetime.fromisoformat(rows[-1]["demand_capture_utc"])
        def vintage(at):
            result = {}
            for r in rows:
                t = datetime.fromisoformat(r["hour_end_utc"])
                if datetime.fromisoformat(r["day_ahead_capture_utc"]) <= at:
                    result[t] = {"DF": float(r["day_ahead_mwh"])}
                if datetime.fromisoformat(r["demand_capture_utc"]) <= at:
                    result[t]["D"] = float(r["demand_mwh"])
            return result
        first = vintage(captured)
        prediction, = outlooks(first, captured)
        self.assertEqual(prediction.endAt, END)
        self.assertEqual((prediction.forecastMWh, prediction.usualForecastMWh), (323581, 277263))
        self.assertEqual((prediction.changePct, prediction.thresholdPct), (16.705, 11.017))
        self.assertEqual(prediction.direction, "high")
        self.assertEqual(list(outlook_check(prediction, first, verified)), [])
        check, = outlook_check(prediction, vintage(verified), verified)
        self.assertEqual(check.outcome, "support")
        for value in ["323,019", "285,677", "-0.17%", "+13.07%"]:
            self.assertIn(value, check.text)

    @skipUnless(os.getenv("RICHMAN_TEST_EIA_GRID"), "optional EIA capture")
    def test_cached_official_response_can_supply_separate_future_forecasts(self):
        rows = parse_grid(Path(os.environ["RICHMAN_TEST_EIA_GRID"]).read_bytes())
        through = max(t for t, pair in rows.items() if "D" in pair)
        future = outlooks(rows, through)
        for item in future:
            self.assertGreater(item.endAt - 3 * HOUR, through)
            self.assertEqual(sum(rows[t]["DF"] for t in block(item.endAt)), item.forecastMWh)
            self.assertTrue(all("D" not in rows[t] for t in block(item.endAt)))
