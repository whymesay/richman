"""Small synthetic panels deliberately contain a future shock and grouped market moves."""

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np
import pandas as pd
from pydantic import ValidationError

from backend.equity_composite import timeline
from backend.equity_downside import FACTORS, TEST_START, FrozenModel, features, unseen
from backend.tests.test_equity_judgment import MARKET, filings, prices
from scripts.equity_oos.evaluate import check_inputs, evaluate, freeze, gates
from scripts.equity_oos.metrics import bootstrap, compare, daily, scored
from scripts.equity_oos.model import fit, training_set
from scripts.equity_oos.panel import (
    CUTOFF,
    DAYS,
    FIRST,
    PLAN,
    ROSTER,
    THROUGH,
    compressed,
    digest,
    member,
    outcome,
    read_prices,
    write_json,
)

CIKS = [str(800000 + n).zfill(10) for n in range(1, 40)]
TRAIN = [k for k in CIKS if not unseen(k)][:6]
HELD = [k for k in CIKS if unseen(k)][:2]


def fake_panel(test=False, h=20):
    rng = np.random.default_rng(9931)
    data = []
    for i in range(FIRST, len(DAYS) - h, h):
        if (test and i < CUTOFF) or (not test and i + h >= CUTOFF):
            continue
        for j, cik in enumerate(TRAIN + (HELD if test else [])):
            x = rng.normal(0, .1, len(FACTORS))
            value = -1 if x[0] + rng.normal(0, .09) > 0 else 1
            data.append({
                "signal": str(DAYS[i]), "entry": str(DAYS[i + 1]), "exit": str(DAYS[i + h]),
                "filed": "2012-02-02", "financialDate": "2012-02-03",
                "cik": cik, "symbol": f"T{j}", "horizon": h, "move": value, "open": 100,
                "close": 100 + value, "dividendPct": .2, "spyMove": .5, "spyDividendPct": .1,
                "original": ["bullish", "neutral", "bearish"][j % 3], **dict(zip(FACTORS, x, strict=True)),
            })
    return pd.DataFrame(data)


class PublicTapeTest(TestCase):
    def test_feature_window_does_not_consult_future_prices_or_filings(self):
        stock, spy = prices(), prices(MARKET)
        full = timeline(stock, spy, filings())
        i = full.calendar.index(date(2025, 10, 20))
        day = full.calendar[i]
        cut = timeline(stock.model_copy(update={"bars": [b for b in stock.bars if b.sessionDate <= day]}),
                       spy.model_copy(update={"bars": [b for b in spy.bars if b.sessionDate <= day]}),
                       [r for r in filings() if r.filed < day])
        x = features(full, i)
        self.assertIsNotNone(x)
        self.assertEqual(x, features(cut, i))
        self.assertEqual(len(x), len(FACTORS))
        self.assertIsNone(features(full, 201))
        del full.spy[full.calendar[i - 251]]
        self.assertIsNone(features(full, i))
        del cut.stock[cut.calendar[i - 252]]
        self.assertIsNone(features(cut, i))

    def test_entry_dividend_excluded_and_future_hole_never_backfilled(self):
        line = timeline(prices(), prices(MARKET), filings())
        i = DAYS.index(date(2025, 10, 20))
        div = dict.fromkeys(DAYS, 0.0)
        div[DAYS[i + 1]], div[DAYS[i + 2]] = 100, 1
        row = outcome(line, i, 20, div, div)
        self.assertEqual(row[1:3], [DAYS[i + 1], DAYS[i + 20]])
        self.assertAlmostEqual(row[6], 100 / line.stock[DAYS[i + 1]].open)
        self.assertEqual(row[8], 1)
        del line.stock[DAYS[i + 5]]
        self.assertIsNone(outcome(line, i, 20, div, div))

    def test_membership_is_inclusive_at_entry_exclusive_at_exit(self):
        issuer = {"membership": [["2013-06-03", "2019-02-05"], ["2020-01-01", ""]]}
        self.assertFalse(member(issuer, "2013-06-01"))
        self.assertTrue(member(issuer, "2013-06-03"))
        self.assertTrue(member(issuer, "2019-02-04"))
        self.assertFalse(member(issuer, "2019-02-05"))
        self.assertTrue(member(issuer, "2026-01-01"))

    def test_invalid_price_is_a_hole_but_split_ambiguity_is_fatal(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "market.csv"
            csv = ("Date,Open,High,Low,Close,Volume,Stock Splits,Dividends\n"
                   "2023-01-03,2,3,1,2,10,0,0\n2023-01-04,2,1,2,3,10,0,0\n")
            path.write_text(csv)
            tape, _, missing = read_prices(path, "A")
            self.assertEqual((len(tape.bars), missing), (1, ["2023-01-04"]))
            path.write_text(csv.replace("3,10,0,0", "3,10,2,0"))
            with self.assertRaisesRegex(ValueError, "action_day"):
                read_prices(path, "A")


class FreezeTest(TestCase):
    def test_issuer_and_future_shocks_cannot_change_model(self):
        raw = fake_panel()
        test = fake_panel(test=True)
        test["move"] = 1000
        held = raw[raw.cik == TRAIN[0]].copy()
        held["cik"], held["move"], held[FACTORS[0]] = HELD[0], -90, 900
        crossed = raw.iloc[[-1]].copy()
        crossed["exit"] = "2022-01-05"
        mixed = pd.concat([raw, test, held, crossed])
        self.assertEqual(fit(mixed), fit(raw))
        self.assertEqual(len(training_set(mixed, TEST_START)), len(raw))
        with self.assertRaisesRegex(ValueError, "issuer_leakage"):
            check_inputs(pd.concat([raw, held]), False)
        with self.assertRaisesRegex(ValueError, "out_of_sample_training"):
            fit(raw, date(2022, 1, 2))

    def test_reordered_inputs_same_model_invalid_disclosure_and_grid_rejected(self):
        df = fake_panel()
        model = fit(df)
        self.assertEqual(model, fit(df.sample(frac=1, random_state=123)))
        self.assertLess(model.trainedThrough, TEST_START)
        self.assertGreaterEqual(model.bearAbove, .5)
        self.assertLessEqual(model.bullBelow, .45)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            check_inputs(pd.concat([df, df]), False)
        with self.assertRaisesRegex(ValueError, "disclosure"):
            check_inputs(df.assign(financialDate=df.signal), False)
        with self.assertRaisesRegex(ValueError, "grid"):
            check_inputs(df.assign(entry=df.signal), False)
        with self.assertRaisesRegex(ValueError, "return_mismatch"):
            check_inputs(df.assign(move=14), False)
        with self.assertRaisesRegex(ValueError, "training_overlap"):
            scored(df, model)
        with self.assertRaises(ValidationError):
            FrozenModel(**(model.model_dump() | {"terms": model.terms[::-1]}))
        with self.assertRaises(ValidationError):
            FrozenModel(**(model.model_dump() | {"trainedThrough": TEST_START}))

    def test_duplicate_all_symbols_on_one_date_does_not_increase_its_fit_weight(self):
        df = fake_panel()
        extra = df[df.signal == df.signal.min()].copy()
        extras = [k for k in CIKS if k not in TRAIN and not unseen(k)][:len(TRAIN)]
        extra["cik"] = extras
        old, new = fit(df), fit(pd.concat([df, extra]))
        self.assertEqual(old.trainingDays, new.trainingDays)
        np.testing.assert_allclose([t.weight for t in old.terms], [t.weight for t in new.terms], atol=1e-10)

    def test_freeze_then_replay_check_hash_and_output_refusal(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            dest = folder / "frozen"
            panel = folder / "panel"
            panel.mkdir()
            dev, test = fake_panel(), fake_panel(True)
            cases = pd.concat([test, fake_panel(True, 5), fake_panel(True, 60)])
            with compressed(panel / "development.csv.gz") as out:
                dev.to_csv(out, index=False)
            freeze(panel / "development.csv.gz", dest)
            with self.assertRaises(FileExistsError):
                freeze(panel / "development.csv.gz", dest)
            cases.to_csv(panel / "test.csv.gz", index=False)
            test.iloc[:8].to_csv(panel / "current.csv.gz", index=False)
            pd.DataFrame(columns=["phase", "signal", "move", *FACTORS]).to_csv(panel / "offsets.csv.gz", index=False)
            spy = pd.DataFrame({"date": DAYS, "open": 100, "close": 100, "dividend": 0})
            spy.to_csv(panel / "spy.csv", index=False)
            companies = [{"cik": k, "symbol": "T" + str(i), "status": "available", "heldOut": unseen(k),
                          "test20": {"eligible": test.signal.nunique()}, "current": "eligible"}
                         for i, k in enumerate(TRAIN + HELD)]
            write_json(panel / "inputs.json", {
                "plan": PLAN, "roster": ROSTER, "through": str(THROUGH), "companies": companies,
                "membershipWindows": {"mapped": len(test)},
                "files": {file.name: digest(file) for file in panel.iterdir()},
            })
            evaluate(panel, dest, folder / "result")
            stats = json.loads((folder / "result/report.json").read_text())
            self.assertEqual(stats["unseen"]["issuers"], 2)
            self.assertEqual(stats["full"]["eligible"], len(test))
            self.assertFalse(stats["passed"])
            self.assertEqual(stats["phases"][0]["hits"], stats["full"]["candidate"]["hits"])
            self.assertEqual(len(stats["years"]), 5)
            (dest / "model.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "model_mismatch"):
                evaluate(panel, dest, folder / "bad")


class ComparisonTest(TestCase):
    def test_same_dates_baseline_decline_recall_and_flat_both_wrong(self):
        df = fake_panel(True).iloc[:5].copy()
        df["move"] = [-2, 0, 3, -4, 1]
        df["candidate"] = ["bearish", "bearish", "bearish", "neutral", "bullish"]
        s = compare(df)["candidate"]
        self.assertEqual((s["bear"], s["bearHits"], s["bearRise"], s["hits"], s["rises"]), (3, 1, 1, 2, 2))
        self.assertEqual((s["filledHits"], s["bearRecallPct"], s["leadPp"]), (2, 50, 0))
        self.assertEqual(s["bearMarketDownPct"], 40)

    def test_costs_and_borrow_not_added_to_long_or_abstention(self):
        df = fake_panel(True).iloc[:3].copy()
        df["move"], df["dividendPct"] = [4, -5, -90], [1, 2, 0]
        df["candidate"] = ["bullish", "bearish", "neutral"]
        result = daily(df).iloc[0]
        interest = 3 * (date.fromisoformat(df.exit.iloc[0]) - date.fromisoformat(df.entry.iloc[0])).days / 365
        self.assertAlmostEqual(result.candidate, (5 + 3 - interest) / 2 - .2)
        self.assertAlmostEqual(result.candidateLong, (5 - 3) / 2 - .2)
        self.assertAlmostEqual(result.spy, .4)
        self.assertEqual(daily(df.assign(candidate="neutral")).candidate.iloc[0], 0)
        with self.assertRaisesRegex(ValueError, "unaligned_benchmark"):
            daily(df.assign(spyMove=[1, 2, 3]))

    def test_block_intervals_cluster_copies_and_do_not_approve_zero_shorts(self):
        df = fake_panel(True)
        df["candidate"] = df.original
        test = bootstrap(daily(df))
        more = bootstrap(daily(pd.concat([df] * 3, ignore_index=True)))
        self.assertEqual(test["lead"], more["lead"])
        self.assertEqual(test["bearVsOld"]["high"], 0)
        empty = bootstrap(daily(df.assign(candidate="bullish")))
        self.assertIsNone(empty["bearVsOld"]["low"])
        self.assertIsNone(empty["bearVsHalf"]["point"])
        report = {"full": compare(df.assign(candidate="bullish")), "unseen": None, "intervals": empty, "years": [],
                  "phases": [], "portfolio": {"candidate": {"netPct": 5}, "buyHoldPct": 1}}
        self.assertFalse(gates(report)["bearSupport"])
        self.assertFalse(gates(report)["unseen"])
        self.assertFalse(gates(report)["bearVsOld"])


class LiveExperimentTest(TestCase):
    def test_immutable_experiment_scored_only_for_saved_horizon_and_verified_tapes(self):
        from unittest.mock import patch

        from backend.equity_experiment import experimental_call
        from backend.equity_forward import FrozenCall
        from backend.equity_forward import evaluate as settle
        from backend.tests.test_equity_judgment import KEY, NOW

        stock, spy = prices(), prices(MARKET)
        day = stock.bars[-21].sessionDate
        line = timeline(stock.model_copy(update={"bars": stock.bars[:-20]}),
                        spy.model_copy(update={"bars": spy.bars[:-20]}), filings())
        params = fit(fake_panel())
        with patch("backend.equity_experiment.artifact", return_value=("1" * 64, params)):
            trial = experimental_call(line, day)
            self.assertIsNotNone(trial)
            self.assertLessEqual(len(trial.drivers), 3)
            self.assertIsNone(experimental_call(line, stock.through))
            self.assertIsNone(experimental_call(timeline(prices(), None, filings()), stock.through))
            self.assertEqual(trial.modelId, "1" * 64)
            self.assertEqual(trial.trainedThrough, params.trainedThrough)
        with patch("backend.equity_experiment.artifact", return_value=None):
            self.assertIsNone(experimental_call(line, day))
        saved = FrozenCall(
            instrumentId=KEY, rule="consensus-v1", version="a" * 64, recordedAt=NOW,
            call=line.calls[day], financials=line.filings[line.calls[day].financialDate],
            spyClose=line.spy[day].close, experiment=trial.model_copy(update={"direction": "bearish"}),
        )
        stock_map, spy_map = ({b.sessionDate: b for b in h.bars} for h in (stock, spy))
        self.assertIsNone(settle(saved, stock_map, spy_map, day, 20).experimentCorrect)
        self.assertIsNone(settle(saved, stock_map, spy_map, stock.through, 5).experimentCorrect)
        self.assertFalse(settle(saved, stock_map, spy_map, stock.through, 20).experimentCorrect)
        old = FrozenCall.model_validate(saved.model_dump(exclude={"experiment"}))
        self.assertIsNone(settle(old, stock_map, spy_map, stock.through, 20).experimentCorrect)
        del spy_map[stock.through]
        self.assertIsNone(settle(saved, stock_map, spy_map, stock.through, 20).experimentCorrect)

    def test_zero_volume_or_demo_cannot_receive_a_trial(self):
        from backend.equity_experiment import experimental_call
        from backend.equity_history import sample
        from backend.tests.test_equity_judgment import KEY

        line = timeline(prices(), prices(MARKET), filings())
        line.history.bars[-240].volume = 0
        self.assertIsNone(features(line, len(line.calendar) - 1))
        demo = timeline(sample(KEY), sample(MARKET), [])
        self.assertIsNone(experimental_call(demo, demo.history.through))
