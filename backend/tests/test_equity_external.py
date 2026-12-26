"""Holdings dates, forward-only annual fitting, and paired out-of-sample accounting."""

import json
import os
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

import numpy as np
import pandas as pd

from backend.equity_composite import timeline
from backend.tests.test_equity_judgment import MARKET, filings, prices
from scripts.equity_bear.factors import assign
from scripts.equity_bear.panel import read_ledger
from scripts.equity_external.inputs import Tape, identity, market
from scripts.equity_external.metrics import BENCHMARKS, books, quotas, statistics
from scripts.equity_external.model import ADDED, ASSETS, GRID, TERMS, TRAIN, YEARS, check_plan, fit, score, train
from scripts.equity_external.model import prices as features
from scripts.equity_external.roster import canonical
from scripts.equity_external.settle import forecasts
from scripts.equity_oos.panel import DAYS, digest


def examples(years, dev=False):
    gen = np.random.default_rng(84)
    data = []
    for year in years:
        for month in (1, 4, 7, 10):
            signal = date(year, month, 2)
            for group in (["Dev"] if dev else ["A", "B"]):
                for j in range(8):
                    i = (100 if dev else 200 if group == "A" else 300) + j
                    side = "bearish" if j == 2 else "bullish" if j in (0, 1) else "neutral"
                    r = dict(zip(TERMS, gen.normal(size=len(TERMS)), strict=True))
                    r.update(cik=str(i).zfill(10), symbol=f"T{i}", signal=str(signal), group=group, original=side,
                             move=(4-j)*2., entry=str(signal + timedelta(days=1)), exit=str(signal + timedelta(days=28)),
                             dividendPct=.1, spyMove=1., spyDividendPct=.3, ijrMove=-1., ijrDividendPct=.1,
                             iwmMove=.5, iwmDividendPct=.2, growth=3., operations="neutral", valuation="neutral",
                             idio63=float(j), max21=np.nan, status="complete")
                    data.append(r)
    return pd.DataFrame(data)


def fitted():
    return train(examples(range(2018, 2026), True), set())


class ExternalCohort(TestCase):
    def test_calendar_starts_and_no_overlaps(self):
        check_plan()
        self.assertEqual((len(TRAIN), len(GRID)), (98, 87))
        self.assertEqual(DAYS[GRID[-1]+20], date(2026, 12, 4))
        self.assertEqual(set(np.diff(GRID)), {20})
        self.assertEqual(canonical("Redwood & Pines Corporation"), canonical("Redwood and Pines, Inc."))
        self.assertNotEqual(canonical("Redwood Bank"), canonical("Redwood Bancorp"))

    def test_public_day_excluded_anchor_is_in_report_share_units(self):
        row = {"membership": [["2021-01-11", "2021-04-13"]], "cik": "0000000001"}
        anchor = {"holdingSession": "2020-12-31", "holdingPrice": 40.}
        fund = {(row["cik"], "2021-01-10"): anchor}
        source = Tape({date(2020, 12, 31): (18., 20., 0.)}, {date(2021, 5, 1): 2.}, [], [], [])
        with self.assertRaisesRegex(ValueError, "outside_fund"):
            identity(row, date(2021, 1, 10), fund, source)
        with self.assertRaisesRegex(ValueError, "outside_fund"):
            identity(row, date(2021, 4, 13), fund, source)
        record, status = identity(row, date(2021, 1, 11), fund, source)
        self.assertEqual((record["anchorPrice"], status), (40., "ok"))
        anchor["holdingPrice"] = 42.
        self.assertEqual(identity(row, date(2021, 1, 12), fund, source)[1], "mismatchedAnchor")
        del source.prices[date(2020, 12, 31)]
        self.assertEqual(identity(row, date(2021, 1, 12), fund, source)[1], "missingAnchor")

    def test_no_trade_split_starts_a_new_segment_without_erasing_earlier_quotes(self):
        with TemporaryDirectory() as temp:
            dst = Path(temp) / "TEST.csv"
            dst.with_suffix(".meta").write_text(json.dumps({"symbol": "TEST", "currency": "USD",
                "exchangeTimezoneName": "America/New_York", "instrumentType": "EQUITY"}))
            dst.write_text("Date,Open,High,Low,Close,Volume,Dividends,Stock Splits\n"
                           "2022-05-02,100,101,99,100,888,1,0\n2022-05-03,100,101,99,100,0,0,2\n"
                           "2022-05-04,102,107,98,104,1001,0,0\n")
            tape = market(dst)
            self.assertEqual(tape.breaks, [date(2022, 5, 3)])
            self.assertEqual([len(segment) for segment in tape.segments], [1, 1])
            self.assertNotIn(date(2022, 5, 3), tape.prices)
            self.assertEqual(tape.prices[date(2022, 5, 2)][2], 1.)

    def test_missing_cash_or_ohlc_leaves_a_gap_not_a_zero_dividend(self):
        with TemporaryDirectory() as temp:
            dst = Path(temp) / "TEST.csv"
            dst.with_suffix(".meta").write_text(json.dumps({"symbol": "TEST", "currency": "USD",
                "exchangeTimezoneName": "America/New_York", "instrumentType": "EQUITY"}))
            dst.write_text("Date,Open,High,Low,Close,Volume,Dividends,Stock Splits\n"
                           "2022-05-02,,,,,0,,0\n2022-05-03,100,101,99,100,99,,0\n"
                           "2022-05-04,102,107,98,104,1001,0,0\n")
            tape = market(dst)
            self.assertEqual(tape.invalid, ["2022-05-02", "2022-05-03"])
            self.assertEqual(list(tape.prices), [date(2022, 5, 4)])
            self.assertEqual(tape.prices[date(2022, 5, 4)][2], 0.)

    def test_no_future_return_in_filing_reaction(self):
        d = date(2025, 10, 20)
        index = DAYS.index(d)
        line = timeline(prices(), prices(MARKET), filings())
        prior = date(2025, 10, 17)
        got = features(line, index, prior)
        self.assertEqual(got["afterReport"], str(d))
        self.assertIsNotNone(got["reaction"])
        self.assertEqual(got, features(line, index, prior))
        with self.assertRaisesRegex(ValueError, "filing_leakage"):
            features(line, index, d)
        del line.stock[DAYS[index-34]]
        changed = features(line, index, prior)
        self.assertIsNone(changed["idio63"])
        self.assertIsNotNone(changed["max21"])


class AnnualLearning(TestCase):
    def test_later_prices_and_holdout_companies_never_affect_prior_fit(self):
        training = examples(range(2018, 2026), True)
        baseline = train(training, set())
        self.assertEqual(list(baseline), list(map(str, YEARS)))
        for year, model in baseline.items():
            self.assertLess(model["end"], year + "-01-01")
            self.assertGreater(model["weights"]["idio63"], 0)
            self.assertEqual(model["weights"]["max21"], 0.)
        with self.assertRaisesRegex(ValueError, "issuer_leakage"):
            train(training, {training.cik.iloc[0]})
        with self.assertRaisesRegex(ValueError, "annual_fit"):
            fit(training, 2020)
        training.loc[training.signal >= "2023", "move"] *= -1
        changed = train(training, set())
        self.assertEqual(baseline["2023"], changed["2023"])
        self.assertNotEqual(baseline["2024"], changed["2024"])
        # A prior-year signal settling this year is still excluded.
        rollover = training.copy()
        rollover.loc[rollover.signal == "2022-10-02", "exit"] = "2023-01-03"
        self.assertLess(train(rollover, set())["2023"]["n"], baseline["2023"]["n"])

    def test_same_quotas_across_groups_per_day_and_ablations(self):
        cases, fits = examples(YEARS), fitted()
        ranked = score(cases, fits)
        included = cases.join(ranked.drop(columns=ASSETS))
        self.assertTrue(all(q["fixed"] == q["original"] == q["yearly"] for q in quotas(included)))
        for factor in ADDED:
            self.assertEqual(ranked[factor+"Removed"].eq("bearish").sum(), 56)
        self.assertFalse("move" in ranked)
        pd.testing.assert_frame_equal(ranked, score(cases.assign(move=1e9, spyMove=-1e8), fits))
        reversed_list = cases.sample(frac=1., random_state=7)
        pd.testing.assert_frame_equal(ranked, score(reversed_list, fits).sort_index())
        with self.assertRaisesRegex(ValueError, "wrong_training_period"):
            score(cases, dict(fits, **{"2020": fits["2023"]}))

    def test_three_realistic_benchmarks_and_cost_stress(self):
        cases = examples(YEARS)
        cases = cases.join(score(cases, fitted()).drop(columns=ASSETS))
        daily = books(cases)
        self.assertTrue(np.allclose(daily.iwm, .5))
        self.assertTrue(np.allclose(daily.ijr, -1.1))
        self.assertTrue(np.allclose(daily.spy, 1.1))
        report, _ = statistics(cases, dict.fromkeys(BENCHMARKS, 30.), dict(matched=True, missing=1))
        self.assertEqual(report["costs"]["base"]["iwmHold"], 29.8)
        self.assertFalse(report["gates"]["yearly"]["passed"])
        self.assertEqual(report["evidence"]["idio63"]["auc"]["point"], 100.)
        self.assertEqual(report["evidence"]["max21"]["auc"]["point"], 50.)
        self.assertEqual(report["intervals"]["yearly"]["direction"]["bearVsFixed"]["valid"], 10000)
        for method in ("original", "fixed", "yearly"):
            self.assertLess(report["costs"]["stress"][method], report["costs"]["base"][method])
            self.assertLess(report["costs"]["base"][method], report["costs"]["zero"][method])
        with self.assertRaisesRegex(ValueError, "invalid_iwm"):
            books(cases.assign(iwmMove=np.nan))
        identical = cases.assign(fixed=cases.original, yearly=cases.original)
        check = books(identical)
        self.assertTrue(check.yearly.eq(check.fixed).all())
        flat = pd.Series(0., index=cases.index)
        self.assertEqual(assign(cases, flat).eq("bearish").sum(), 56)


@skipUnless(os.environ.get("RICHMAN_BREADTH_EXTERNAL"), "optional external N-PORT archive")
class ExternalArchive(TestCase):
    def test_reopen_public_frozen_holdings(self):
        root = Path(os.environ["RICHMAN_BREADTH_EXTERNAL"])
        x = root / "external"
        funds = {"spy": root / "large/market/SPY.csv", "ijr": root / "small/market/IJR.csv", "iwm": x / "market/IWM.csv"}
        rows, companies, seal = forecasts(x, x/"train", x/"ledger", funds)
        self.assertEqual(len(companies), 1301)
        self.assertEqual(len(quotas(rows)), 174)
        report = json.loads((x/"results/report.json").read_bytes())
        self.assertEqual(seal["ledger"], report["ledgerSha"])
        self.assertEqual(report["outcomeSha"], digest(x/"results/outcomes.csv.gz"))
        frame = read_ledger(x/"results/outcomes.csv.gz")
        self.assertEqual(len(rows), len(frame))
        self.assertFalse(report["promoted"])
        self.assertTrue((rows.holdingFiled < rows.signal).all())
        self.assertTrue(rows.anchorDifferencePct.abs().le(2.000001).all())
