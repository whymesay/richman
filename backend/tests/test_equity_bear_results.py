"""Accounting, paired inference, failure diagnostics and fixed promotion gates."""

from datetime import date, timedelta
from unittest import TestCase

import numpy as np
import pandas as pd

from scripts.equity_bear.diagnosis import shorts
from scripts.equity_bear.factors import FACTORS, predict
from scripts.equity_bear.settle import bounds, coverage, returns
from scripts.equity_bear.statistics import (
    BOOKS,
    FAMILY,
    TARGETS,
    book_days,
    cumulate,
    evidence,
    gates,
    interval,
    paired,
    sample_indices,
)


def series(n=18):
    records = []
    for i in range(n):
        d = date(2021, 4, 1) + timedelta(days=31*i)
        for j, move in enumerate([-10., 3., 4., 0.]):
            records.append({
                **dict.fromkeys(FACTORS, np.nan),
                "signal": str(d), "entry": str(d + timedelta(days=1)), "exit": str(d + timedelta(days=29)),
                "group": "A", "cik": str(j).zfill(10), "symbol": f"SYM{j}", "status": "complete",
                "original": ["bullish", "bearish", "neutral", "neutral"][j],
                "operations": "bearish", "valuation": "neutral", "growth": j - 2,
                "move": move, "dividendPct": 1., "spyMove": 4., "spyDividendPct": .5,
                "ijrMove": -1., "ijrDividendPct": .8, "cover": float(5 - j),
            })
    frame = pd.DataFrame(records)
    return frame.join(predict(frame).drop(columns=["signal", "group", "cik"]))


def passing():
    old = {"bearHits": 109, "hits": 230, "bearRecallPct": 20}
    new = {"bearHits": 130, "hits": 243, "bearRecallPct": 21, "bear": 202, "bearDays": 55}
    offered = {"original": old, "candidate": new}
    net = dict.fromkeys([*BOOKS, "spyHold", "ijrHold"], 10.)
    net["candidate"] = 11.
    intervals = {k: {"low": .01} for k in (*TARGETS, "accuracyVsLong", "accuracyVsOld", "bearVsHalf", "bearVsOld")}
    summary = {"summary": offered, "intervals": intervals, "netPct": net,
               "years": [dict(offered, year=y, netPct=net) for y in range(2021, 2027)]}
    return summary, {"A": summary, "B": summary}, {"missing": 0, "matched": True}


class BreadthOutcomes(TestCase):
    def test_no_entry_dividend_no_interpolation_or_shift(self):
        days = tuple(date(2024, 4, d) for d in (1, 2, 3))
        prices = {days[0]: (100., 99., 12.), days[1]: (95., 98., 1.), days[2]: (99., 103., .5)}
        self.assertEqual(returns(prices, days), (100., 103., 3., 1.5))
        del prices[days[1]]
        self.assertIsNone(returns(prices, days))
        self.assertIsNone(returns(prices, ()))

    def test_equal_gross_capital_cash_and_matched_net_costs(self):
        df = series()
        days = book_days(df)
        self.assertEqual(len(days), 18)
        self.assertTrue(days.candidateN.eq(2).all())
        self.assertAlmostEqual(days.candidate.iloc[0], (10 - 1 - .2 - 3*28/365 + 0 + 1 - .2) / 2)
        self.assertAlmostEqual(days.original.iloc[0], (-10 + 1 - .2 - 3 - 1 - .2 - 3*28/365) / 2)
        self.assertAlmostEqual(days.candidateLong.iloc[0], ((-10+1) + 1) / 2 - .2)
        self.assertAlmostEqual(days.spy.iloc[0], 4.3)
        self.assertAlmostEqual(days.ijr.iloc[0], -.4)
        self.assertAlmostEqual(days.universe.iloc[0], .05)
        self.assertAlmostEqual(book_days(df, 0, 0).candidate.iloc[0], 5.)
        cash = book_days(df.assign(candidate="neutral", original="neutral"))
        self.assertTrue(cash[["candidate", "candidateLong", "original"]].eq(0).all().all())
        self.assertAlmostEqual(cumulate(pd.Series([-10., 10.]))["netPct"], -1.)
        self.assertAlmostEqual(cumulate(pd.Series([-10., 10.]))["drawdownPct"], -10.)
        with self.assertRaisesRegex(ValueError, "invalid_portfolio"):
            cumulate(pd.Series([-100., 200.]))
        with self.assertRaisesRegex(ValueError, "unmatched_books"):
            book_days(df.assign(candidate="neutral"))
        with self.assertRaisesRegex(ValueError, "overlapping_holds"):
            book_days(df.assign(exit="2030-01-01"))
        for broken in (df.assign(entry=df.signal), df.assign(status="missing"), df.assign(move=np.nan),
                       df.assign(ijrDividendPct=-1), pd.concat([df, df.iloc[:1]])):
            with self.assertRaisesRegex(ValueError, "invalid_book"):
                book_days(broken)

    def test_missing_prices_keep_direction_denominators_and_prior_quota(self):
        df = series(2)
        df.loc[df.index[0], ["move", "status"]] = [np.nan, "missing"]
        limits = bounds(df)
        self.assertEqual(limits["candidate"]["bear"], dict(n=2, unknown=1, hits=1, low=50., high=100.))
        self.assertEqual(limits["original"]["bear"]["unknown"], 0)
        self.assertEqual(limits["original"]["bull"]["unknown"], 1)
        self.assertEqual(limits["candidate"]["all"]["n"], 4)
        names = [dict(cik=c, status="available", membership=[["2021-01-01", ""]], coverage={"eligible": 2})
                 for c in df.cik.unique()]
        checks = coverage(df.assign(interestStatus="ok"), names)
        self.assertTrue(checks["matched"])
        self.assertEqual(checks["missing"], 1)
        self.assertEqual(checks["eligible"], 8)
        self.assertTrue(all(q["candidate"] == [1, 1, 2] for q in checks["quotas"]))

    def test_future_market_is_an_accounting_bridge_only(self):
        df = series(4)
        names = list(df[df.original == "bearish"].index)
        df.loc[names, "move"] = [-10., 3., 12., -.1]
        report = shorts(df, "original")
        self.assertAlmostEqual(sum(report["bridge"].values()), report["meanPct"])
        self.assertEqual(report["missInRally"], 2)
        self.assertEqual(report["missButLag"], 1)
        self.assertEqual(report["hitButLoss"], 1)
        self.assertEqual(report["profit"], 1)
        self.assertGreater(report["breakevenPct"], 50)
        self.assertEqual(report["shareOver10"], 25.)
        self.assertEqual(report["worst"][0]["move"], 12.)
        attribution = report["context"]
        self.assertAlmostEqual(attribution["selectionPp"] + attribution["mixPp"] + attribution["basePct"], 50.)
        self.assertEqual(attribution["worstDecile"], 1)
        self.assertGreater(attribution["lossSharePct"], 50)
        self.assertEqual(shorts(df.assign(candidate="neutral"), "candidate"), {"n": 0})
        pd.testing.assert_series_equal(predict(df).candidate, predict(df.assign(spyMove=-200)).candidate)


class BreadthInference(TestCase):
    def test_calendar_resampling_and_direction_against_same_names(self):
        idx = sample_indices(18, 3)
        self.assertEqual(idx.shape, (5000, 18))
        self.assertTrue(((idx[:, 1::3] - idx[:, ::3]) % 18 == 1).all())
        self.assertTrue((idx[:, 0] == 17).any())
        np.testing.assert_array_equal(idx, sample_indices(18, 3))
        with self.assertRaisesRegex(ValueError, "too_few_days"):
            sample_indices(4, 3)
        df = series()
        ci = paired(book_days(df))
        # Flat stocks count as wrong to a long, not as a fall.
        self.assertEqual(ci["bearVsOld"]["low"], 100.)
        self.assertEqual(ci["bearVsHalf"]["high"], 50.)
        self.assertEqual(ci["accuracyVsOld"]["point"], 50.)
        self.assertEqual(ci["accuracyVsLong"]["point"], 50.)
        self.assertLess(ci["spy"]["low"], ci["ijr"]["low"])
        doubled = pd.concat([df, df.assign(cik="9" + df.cik.str[1:], group="B")], ignore_index=True)
        self.assertEqual(paired(book_days(doubled)), ci)
        empty = paired(book_days(df.assign(original="neutral", candidate="neutral")))
        self.assertIsNone(empty["bearVsOld"]["low"])
        self.assertIsNone(empty["accuracyVsLong"]["point"])

    def test_factors_ablations_corrected_intervals_and_undefined_resamples(self):
        x = np.r_[.5, np.linspace(0, 1, 5000)]
        self.assertEqual(FAMILY, 12)
        self.assertLess(interval(x, FAMILY)["low"], interval(x)["low"])
        x[-200:] = np.nan
        self.assertIsNone(interval(x)["high"])
        df = series()
        result = evidence(df, book_days(df))
        self.assertEqual(result["factors"]["cover"]["point"], 100.)
        self.assertEqual(result["factors"]["drift"]["point"], 50.)
        self.assertEqual(result["factors"]["drift"]["n"], 0)
        self.assertAlmostEqual(result["confidencePct"], (1-.05/12)*100)
        self.assertEqual(result["leaveOut"]["business"]["changedHits"], 0)
        df["qualityRemoved"] = "neutral"
        with self.assertRaisesRegex(ValueError, "ablation_quota"):
            evidence(df, book_days(df))

    def test_no_promotion_on_neutral_gap_missing_year_or_single_failed_gate(self):
        whole, groups, available = passing()
        self.assertTrue(gates(whole, groups, available)["passed"])
        for update in ({"missing": 1}, {"matched": False}):
            self.assertFalse(gates(whole, groups, available | update)["passed"])
        for key in whole["intervals"]:
            adjusted = dict(whole, intervals=whole["intervals"] | {key: {"low": 0.}})
            self.assertFalse(gates(adjusted, groups, available)["passed"], key)
        for key in ("spyHold", "ijrHold"):
            adjusted = dict(whole, netPct=whole["netPct"] | {key: 11})
            self.assertFalse(gates(adjusted, groups, available)["passed"], key)
        with self.assertRaisesRegex(ValueError, "unexpected_cohort"):
            gates(whole, {"A": whole}, available)
        with self.assertRaisesRegex(ValueError, "unexpected_cohort"):
            gates(dict(whole, years=whole["years"][1:]), groups, available)
        for r in whole["years"][:2]:
            r["candidate"] = r["original"]
        self.assertFalse(gates(whole, groups, available)["improved"])
