"""A new cohort must use the same model and cannot fill a short with a known exit."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from backend import equity_experiment
from backend.company_financials import CATALOG_CIKS
from backend.tests.test_equity_oos import fake_panel
from scripts.equity_oos.diagnostics import attach_costs, score_bands, short_summary
from scripts.equity_oos.midcap_benchmark import compare_etf
from scripts.equity_oos.panel import digest
from scripts.equity_oos.transfer import (
    DAYS,
    GRID,
    MODEL_SHA,
    check_issuers,
    check_population,
    extract,
    judge,
    rank_sides,
    roster_hash,
)


def candidates() -> pd.DataFrame:
    return pd.DataFrame([
        {"cik": f"{i:010}", "signal": str(DAYS[GRID[d]]), "original": v, "score": p,
         "exit": "" if i == 2 else str(DAYS[GRID[d] + 20])}
        for d, items in enumerate([
            [(1, "bullish", .5), (2, "neutral", .9), (3, "bearish", .2)],
            [(4, "bullish", .5), (5, "neutral", .5), (6, "bearish", .5)],
            [(7, "neutral", .9), (8, "neutral", .2)],
        ]) for i, v, p in items
    ])


class TransferTest(TestCase):
    def test_etf_entry_dividends_only_for_previous_holders_and_no_gap_imputation(self):
        frame = fake_panel(test=True)
        frame["fixed"] = frame.original
        frame["ranked"] = frame.original
        periods = sorted(frame.signal.unique())
        tape = pd.DataFrame({"open": 100., "close": 100., "dividend": 0.}, index=[str(d) for d in DAYS])
        tape.loc[frame.entry.unique(), "dividend"] = 1.
        tape.loc[frame.exit.unique(), "dividend"] = 2.
        stats = compare_etf(frame, tape, periods)
        self.assertAlmostEqual(stats["sameWindows"]["meanPct"], 1.8)
        self.assertAlmostEqual(stats["passivePct"], len(periods) * 3 - 1 - .2)
        self.assertEqual(stats["fixed"], stats["ranked"])
        with self.assertRaisesRegex(ValueError, "missing_etf_dates"):
            compare_etf(frame, tape.drop(index=frame.entry.iloc[0]), periods)

    def test_right_direction_can_still_lose_and_flat_is_a_miss(self):
        frame = fake_panel(test=True).iloc[:4].copy()
        frame["move"] = [-.2, -.8, -2., 0.]
        frame["dividendPct"] = [0., .5, .5, 0.]
        frame["fixed"] = "bearish"
        priced = attach_costs(frame)
        report = short_summary(priced, "fixed")
        self.assertEqual(report["cases"], 4)
        self.assertEqual(report["profitable"], 1)
        self.assertEqual(report["rightButNotProfitable"], 2)
        self.assertEqual(report["worst"]["symbol"], frame.iloc[3].symbol)
        self.assertIsNone(short_summary(priced.iloc[0:0], "fixed")["worst"])
        with self.assertRaisesRegex(ValueError, "invalid_trade"):
            attach_costs(frame.assign(dividendPct=-.5))

    def test_post_test_descriptions_include_neutral_calls_and_both_edges(self):
        frame = fake_panel(test=True).iloc[:5].copy()
        frame["score"] = [0., .499999, .5, .549999, 1.]
        frame["move"] = [-1., -3., 0., 10., 2.]
        bands = score_bands(frame)
        self.assertEqual([(b["min"], b["n"], b["down"], b["up"]) for b in bands],
                         [(0, 1, 1, 0), (45, 1, 1, 0), (50, 2, 0, 1), (95, 1, 0, 1)])
        with self.assertRaisesRegex(ValueError, "invalid_score"):
            score_bands(frame.assign(score=float("nan")))

    def test_ranks_keep_daily_quotas_stable_and_ignore_future_price_coverage(self):
        panel = candidates()
        expected = ["neutral", "bearish", "bullish", "bearish", "neutral", "bullish", "neutral", "neutral"]
        self.assertEqual(rank_sides(panel).tolist(), expected)
        shuffled = panel.drop(columns="exit").sample(frac=1, random_state=821)
        self.assertEqual(rank_sides(shuffled).sort_index().tolist(), expected)
        # A missing label for the strongest short may not promote the second name.
        decisions = rank_sides(panel)[panel.exit != ""]
        self.assertEqual(int((decisions == "bearish").sum()), 1)
        self.assertEqual(decisions.loc[0], "neutral")

    def test_duplicate_observations_and_bad_scores_rejected(self):
        panel = candidates()
        for invalid in (pd.concat([panel, panel], ignore_index=True), panel.assign(score=1.1),
                        panel.assign(score=float("nan")), panel.assign(original="other")):
            with self.assertRaisesRegex(ValueError, "invalid_rank_panel"):
                rank_sides(invalid)

    def test_reused_symbol_and_issuer_are_both_excluded(self):
        listed = {"cik": "0000000041", "symbol": "ZXAA"}
        trial = {"cik": "0000000042", "symbol": "ZXAB"}
        check_issuers([listed], [trial])
        for group in ([trial, trial], [{**trial, "symbol": listed["symbol"]}],
                      [{**trial, "cik": listed["cik"]}], [{**trial, "cik": next(iter(CATALOG_CIKS.values()))}]):
            with self.assertRaisesRegex(ValueError, "transfer_issuer_overlap"):
                check_issuers([listed], group)
        with self.assertRaisesRegex(ValueError, "transfer_invalid_issuer"):
            check_issuers([listed], [{**trial, "cik": "42"}])

    def test_even_unsettled_names_must_be_members_and_known_on_signal_day(self):
        frame = candidates().iloc[1:2].assign(symbol="ZXBC", filed="2018-01-01", financialDate="2018-01-02")
        registry = [{"symbol": "ZXBC", "cik": "0000000002", "name": "Issuer", "sector": "Sector",
                     "membership": [["2021-01-01", ""]], "windows": {"outcomeGap": 1}}]
        check_population(frame, registry)
        with self.assertRaisesRegex(ValueError, "transfer_missing_stock"):
            check_population(frame.iloc[0:0], registry)
        with self.assertRaisesRegex(ValueError, "disclosure_lookahead"):
            check_population(frame.assign(financialDate=frame.signal), registry)
        with self.assertRaisesRegex(ValueError, "transfer_ineligible_stock"):
            check_population(frame.assign(signal="2022-01-01"), registry)
        with self.assertRaisesRegex(ValueError, "transfer_ineligible_stock"):
            check_population(frame, [{**registry[0], "membership": [["2021-01-01", frame.signal.iloc[0]]]}])
        self.assertEqual(roster_hash(registry), roster_hash([{**registry[0], "windows": {}}]))
        self.assertNotEqual(roster_hash(registry), roster_hash([{**registry[0], "name": "Other"}]))

    def test_modified_weights_do_not_receive_the_validation_badge(self):
        self.assertEqual(digest(equity_experiment.ARTIFACT), MODEL_SHA)
        self.assertEqual(equity_experiment.artifact()[0], MODEL_SHA)
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "model.json"
            model = json.loads(equity_experiment.ARTIFACT.read_bytes())
            model["intercept"] += .05
            file.write_text(json.dumps(model))
            equity_experiment.artifact.cache_clear()
            self.addCleanup(equity_experiment.artifact.cache_clear)
            with patch.object(equity_experiment, "ARTIFACT", file):
                self.assertIsNone(equity_experiment.artifact())

    def test_bad_roster_and_bad_weights_fail_before_writing_results(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "results"
            (root / "pool.json").write_text("[]")
            with self.assertRaisesRegex(ValueError, "transfer_roster_changed"):
                extract(root, root, target)
            (root / "model.json").write_text("{}")
            (root / "inputs.json").write_text('{"companies":[]}')
            with self.assertRaisesRegex(ValueError, "transfer_input_changed"):
                judge(root, root, root, target)
            self.assertFalse(target.exists())

    def test_replay_with_missing_exit_keeps_first_decisions_and_detects_modified_panel(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "sample"
            sample.mkdir()
            data = fake_panel(test=True)
            row = data.iloc[0]
            symbols = dict(zip(data.cik, data.symbol, strict=True))
            data["symbol"] = data.cik.map(dict(zip(symbols, ["ZX" + chr(65 + i) for i in range(len(symbols))])))
            for col in ("entry", "exit", "horizon", "move", "open", "close", "dividendPct",
                        "spyMove", "spyDividendPct"):
                data.loc[0, col] = None
            tape = sample / "external.csv.gz"
            data.to_csv(tape, index=False)
            members = [{"symbol": group.symbol.iloc[0], "name": "Test", "sector": "Sector", "cik": cik,
                        "windows": {"eligible": len(group) - int(cik == row.cik), "outcomeGap": int(cik == row.cik)},
                        "membership": [["2001-01-01", ""]]} for cik, group in data.groupby("cik")]
            dates = [str(d) for d in DAYS]
            spy = root / "spy.csv"
            pd.DataFrame({"date": dates, "open": 100, "close": 101, "dividend": 0}).to_csv(spy, index=False)
            (root / "inputs.json").write_text('{"companies":[]}')
            (root / "model.json").write_bytes(equity_experiment.ARTIFACT.read_bytes())
            meta = {"roster": roster_hash(members), "main": roster_hash([]), "issuers": members,
                    "dataSha": digest(tape), "spySha": digest(spy), "statuses": {"available": len(members)},
                    "windows": {"eligible": len(data) - 1, "outcomeGap": 1}}
            (sample / "inputs.json").write_text(json.dumps(meta))
            with patch.multiple("scripts.equity_oos.transfer", SECOND=meta["roster"], PLAN=meta["main"]):
                judge(root, root, sample, root / "out")
                predictions = pd.read_csv(root / "out/predictions.csv.gz", keep_default_na=False)
                self.assertEqual(len(predictions), len(data))
                self.assertEqual(predictions.iloc[0].exit, "")
                report = json.loads((root / "out/transfer.json").read_bytes())
                self.assertEqual(report["ranked"]["full"]["eligible"], len(data) - 1)
                self.assertFalse(report["passed"])
                self.assertEqual(report["fixed"]["full"]["original"], report["ranked"]["full"]["original"])
                tape.write_bytes(b"invalid")
                with self.assertRaisesRegex(ValueError, "transfer_input_changed"):
                    judge(root, root, sample, root / "altered")
