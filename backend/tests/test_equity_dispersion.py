"""Risk displays are contemporaneous. They cannot suppress a short or repair a missing price."""

import json
import os
from dataclasses import replace
from datetime import timedelta
from math import exp, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from backend.equity_composite import timeline
from backend.equity_dispersion import residual_volatility_pct
from backend.equity_history import sample
from backend.equity_studies import current_volatility, studies
from backend.research_analysis import BENCHMARK_ID
from scripts.equity_bear.dispersion import DATES, estimate, project, summarize
from scripts.equity_external.ceiling import short_ceiling


class RiskEstimate(TestCase):
    def test_spy_exposure_alone_does_not_inflate_dispersion(self):
        market = [100 * exp(.02 * sin(i)) for i in range(64)]
        stock = [2 * v ** 1.3 * exp(.001 * i) for i, v in enumerate(market)]
        self.assertAlmostEqual(residual_volatility_pct(stock, market), 0, places=10)
        stock[-1] *= 1.4
        risk = residual_volatility_pct(stock, market)
        self.assertGreater(risk, 3.)
        self.assertAlmostEqual(residual_volatility_pct([s/2 for s in stock], market), risk)
        for series in (market[:-1], market+[2.], [10.]*64, [float("nan")]+market[1:], [0]+market[1:]):
            self.assertIsNone(residual_volatility_pct(stock, series))

    def test_no_future_closes_and_no_backfill_across_a_gap(self):
        days = DATES[-80:]
        tape = {d: (1, 10+sin(i)) for i, d in enumerate(days)}
        spy = {d: (1, 2+i) for i, d in enumerate(days)}
        value = estimate(days[-2], tape, spy)
        self.assertGreater(value, 0)
        tape[days[-1]] = (100, 9000)
        self.assertEqual(estimate(days[-2], tape, spy), value)
        tape.pop(days[-6])
        self.assertIsNone(estimate(days[-2], tape, spy))

    def test_reports_only_current_aligned_prices_without_touching_direction(self):
        key = "XNAS:AAPL"
        stock, fund = sample(key), sample(BENCHMARK_ID)
        day = stock.through
        line = timeline(stock, fund, [])
        value = current_volatility(line, day)
        self.assertGreater(value, 0)
        self.assertIsNone(current_volatility(line, day+timedelta(days=1)))
        self.assertIsNone(current_volatility(replace(line, spy={}), day))
        self.assertIsNone(current_volatility(replace(line, benchmark=None), day))
        tape = dict(line.stock)
        tape[day] = tape[day].model_copy(update={"volume": 0})
        self.assertIsNone(current_volatility(replace(line, stock=tape), day))
        for page in studies(key, stock, fund, [], day, {5: "a", 20: "b", 60: "c"}).values():
            self.assertEqual(page.row.current, line.calls[day])
            self.assertEqual(page.row.residualVol63Pct, value)
        self.assertIsNone(studies(key, stock, None, [], day, {20: "d"})[20].row.residualVol63Pct)

    def test_only_contrastable_days_count_and_ties_share_credit(self):
        days = DATES[-80:-60]
        records, paths, values = [], {}, {}
        for i, day in enumerate(days):
            for ticker, move, vol in (("ABC", 11., 2.), ("DEF", 0. if i == 0 else -11., 2. if i == 1 else 1.)):
                records.append(dict(signal=day, original="bearish", status="complete", symbol=ticker,
                                    move=move, dividendPct=0, entry="2024-01-02", exit="2024-01-31"))
                paths[ticker+day] = [max(0., move)]
                values[ticker+day] = vol
        events = summarize(records, paths, values, days)["events"]
        self.assertEqual(events["miss"]["dates"], 19)
        self.assertAlmostEqual(events["loss"]["point"], 97.5)
        self.assertAlmostEqual(events["gain"]["point"], 50/19)


class MissingCeiling(TestCase):
    def setUp(self):
        common = dict(signal="2024-01-02", entry="2024-01-03", exit="2024-01-31",
                      spyMove=.2, spyDividendPct=0., ijrMove=1.2, ijrDividendPct=1., iwmMove=1., iwmDividendPct=.2)
        self.items = [dict(common, symbol="A", cik="1", fixed="bearish", status="missing", missingDays="2024-01-12"),
                      dict(common, symbol="B", cik="2", fixed="bullish", status="complete", move=5., dividendPct=.2)]
        self.other = {"fixed": 12., "spy": 8., "ijr": 10., "iwm": 45.}

    def test_reinserts_full_period_and_includes_both_sides_costs(self):
        result = short_ceiling(self.items, self.other)
        maximum = 100 - .2 - 28 * 3 / 365
        self.assertEqual(result["names"], 2)
        self.assertAlmostEqual(result["maxPeriodPct"], (maximum+5)/2)
        self.assertAlmostEqual(result["maxNetPct"], 12 + 1.12*(maximum+5)/2)
        self.assertAlmostEqual(result["funds"]["ijr"]["netPct"], 12.2)
        target = result["funds"]["iwm"]["grossRequiredPct"]
        self.assertAlmostEqual(1.12*(1+(target+5-.2-28*3/365)/200), 1.45*1.01)
        self.assertNotIn("move", self.items[0])

    def test_never_apply_the_short_bound_to_a_long_or_a_second_gap(self):
        for attribute, value in (("fixed", "bullish"), ("status", "complete"), ("cik", "2"), ("iwmMove", 18.)):
            with self.assertRaises(ValueError):
                short_ceiling([dict(self.items[0], **{attribute: value}), self.items[1]], self.other)
        with self.assertRaises(ValueError):
            short_ceiling(self.items + self.items[:1], self.other)


@skipUnless(os.getenv("RICHMAN_RISK_ARCHIVE"), "set RICHMAN_RISK_ARCHIVE for both extracted research archives")
class RealRisk(TestCase):
    def test_rebuild_from_all_original_shorts_and_frozen_forecasts(self):
        base = Path(os.environ["RICHMAN_RISK_ARCHIVE"])
        web = Path(__file__).resolve().parents[2]/"frontend/src/stocks/validation/data/volatility"
        with TemporaryDirectory() as directory:
            dst = Path(directory)/"rebuilt"
            project(base/"rawinputs", base/"study", dst)
            for filename in ("exposure.json", "readings.json"):
                self.assertEqual((web/filename).read_bytes(), (dst/filename).read_bytes())
            result = json.loads((dst/"exposure.json").read_text())
            self.assertTrue(all(f["grossRequiredPct"] > 100 for f in result["limit"]["funds"].values()))
