"""One-shot snapshot, release lag, adverse outcomes, and the independent verification path."""

import csv
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import pandas as pd

from backend.tests.test_equity_forward_review import DELAYED, FIELDS, READY, bars
from scripts.equity_bear.panel import read_ledger
from scripts.equity_external import forward
from scripts.equity_external.audit import audit, centered, check_holdings, check_outcome, net
from scripts.equity_external.publish import publish
from scripts.equity_external.snapshot import PROTOCOL
from scripts.equity_oos.panel import digest


class Waiting(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rows = pd.DataFrame([
            dict(symbol="TEST", cik="0000000001", group="A", price=100., signal="2026-12-24",
                 original="bullish", fixed="bullish", yearly="bearish"),
            dict(symbol="ALT", cik="0000000002", group="B", price=100., signal="2026-12-24",
                 original="bearish", fixed="bearish", yearly="bullish"),
        ])
        notice = dict(snapshotSha="synthetic", n=2, anchors={}, entry="2026-12-28", exit="2027-01-26")
        for key in ("SPY", "IJR", "IWM", "TEST", "ALT"):
            table = bars("SPY" if key in ("IJR", "IWM") else key)
            if key in ("SPY", "IJR", "IWM"):
                notice["anchors"][key] = table[0][4]
            with (self.root/(key+".csv")).open("x", newline="") as f:
                csv.writer(f).writerows([FIELDS, *table])
        self.notice = notice

    def test_early_data_and_changed_manifest_rejected(self):
        path = Path(__file__).resolve().parents[2]
        self.assertEqual(digest(path/"docs/equity-external-forward.md"), PROTOCOL)
        (self.root/"seal.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "snapshot_manifest_changed"):
            forward.validate(self.root, "wrong")
        with (patch.object(forward, "validate", return_value=(self.notice, self.rows)),
              patch.object(forward, "retrieve") as req):
            result = forward.review(self.root, "", self.root/"future", DELAYED)
            req.assert_not_called()
        self.assertEqual(result["state"], "waiting")
        self.assertFalse((self.root/"future").exists())

    def test_all_costs_and_benchmarks(self):
        with patch.object(forward, "validate", return_value=(self.notice, self.rows)):
            report = forward.review(self.root, "", self.root/"known", READY, self.root)
        self.assertEqual(report["state"], "complete")
        self.assertEqual(report["summary"]["yearly"]["bearHits"], 1)
        self.assertEqual(report["summary"]["original"]["bearHits"], 0)
        self.assertAlmostEqual(report["netPct"]["base"]["yearly"], 10-.2-3*29/365/2)
        self.assertAlmostEqual(report["netPct"]["stress"]["yearly"], 10-.4-6*29/365/2)
        self.assertAlmostEqual(report["netPct"]["zero"]["yearly"], 10.)
        self.assertAlmostEqual(report["netPct"]["base"]["iwm"], 2.8)

    def test_missing_price_remains_unknown_and_blocks_pnl(self):
        (self.root/"TEST.csv").unlink()
        with patch.object(forward, "validate", return_value=(self.notice, self.rows)):
            report = forward.review(self.root, "", self.root/"pending", READY, self.root)
        self.assertEqual(report["state"], "incomplete")
        self.assertIsNone(report["netPct"])
        self.assertEqual(report["bounds"]["yearly"]["bear"]["unknown"], 1)

    def test_no_estimation_when_only_a_benchmark_is_missing(self):
        (self.root/"IJR.csv").unlink()
        with patch.object(forward, "validate", return_value=(self.notice, self.rows)):
            report = forward.review(self.root, "", self.root/"pending", READY, self.root)
        self.assertIsNone(report["netPct"])
        self.assertEqual(report["bounds"]["yearly"]["bear"]["hits"], 1)


class Audit(TestCase):
    def test_rank_ties_and_missing_are_not_dropped(self):
        self.assertEqual(centered([2, "", 2, 1, 4]), [0., 0., 0., -1., 1.])
        self.assertEqual(centered(["", 2]), [0., 0.])
        self.assertEqual(centered([1, 1, 3]), [-.5, -.5, 1.])

    def test_same_day_nport_must_wait(self):
        raw = ["2024-02-20", "2024-05-17"]
        item = {"signal": raw[1], "cik": "123", "holdingFiled": raw[0], "holdingRef": "x", "isin": "id",
                "holdingEnd": "2023-12-31", "holdingSession": "2023-12-29", "holdingPrice": 40,
                "anchorPrice": 40, "anchorDifferencePct": 0}
        data = {(raw[0], "123"): ("x", "id", "2023-12-31", "2023-12-29", 40)}
        check_holdings(item, raw, data, {"2023-12-29": (10, 20)}, {"2024-01-02": 2})
        with self.assertRaisesRegex(ValueError, "premature"):
            check_holdings(dict(item, holdingFiled=raw[1]), raw, data, {}, {})

    def test_no_concealed_gaps_or_fictitious_exit(self):
        calendar = [f"2023-03-{i:02d}" for i in range(1, 22)]
        stock = {day: (50, 50, 0.) for day in calendar}
        calendar_row = {"signal": calendar[0]}
        trade = dict(status="missing", entry=calendar[1], exit=calendar[-1], horizon="20", missingDays=calendar[4],
                     move="", close="", open="", dividendPct="")
        stock.pop(calendar[4])
        self.assertTrue(check_outcome(calendar_row, trade, calendar, stock, {}))
        with self.assertRaisesRegex(ValueError, "incorrectly filled"):
            check_outcome(calendar_row, dict(trade, move="0"), calendar, stock, {})

    def test_short_profit_remains_unbounded_below(self):
        row = dict(entry="2023-01-01", exit="2023-01-31", original="bearish", fixed="bearish", yearly="bearish",
                   spyMove=2, ijrMove=2., iwmMove=2., iwmDividendPct=0., spyDividendPct=0.,
                   ijrDividendPct=0., move=125, dividendPct=.3)
        self.assertAlmostEqual(net([row], .2, 3.)["yearly"], -125.5-90/365)


@skipUnless(os.environ.get("RICHMAN_BREADTH_EXTERNAL"), "optional IWM snapshot")
class RealReplication(TestCase):
    def test_expiration_and_frozen_books(self):
        x = Path(os.environ["RICHMAN_BREADTH_EXTERNAL"])/"external"
        archive = x/"next"
        wrapper = json.loads((archive/"seal.json").read_bytes())
        with TemporaryDirectory() as tmp:
            result = forward.review(archive, digest(archive/"seal.json"), Path(tmp)/"no", DELAYED)
            self.assertEqual(result["state"], "waiting")
        self.assertEqual(result["n"], len(read_ledger(archive/"waiting.csv.gz")))
        self.assertEqual(wrapper["counts"]["yearly"], wrapper["counts"]["original"])
        self.assertEqual(wrapper["counts"]["fixed"], wrapper["counts"]["original"])

    def test_reverify_results_and_rebuild_browser_projection(self):
        root = Path(os.environ["RICHMAN_BREADTH_EXTERNAL"])
        x = root/"external"
        expected = Path(__file__).resolve().parents[2]/"frontend/src/stocks/validation/data/replication"
        # JSON normalizes the audit tuples to arrays.
        self.assertEqual(json.loads(json.dumps(audit(root))), json.loads((x/"audit.json").read_bytes()))
        with TemporaryDirectory() as tmp:
            generated = Path(tmp)/"web"
            publish(x, generated)
            def hashes(p):
                return {f.name: digest(f) for f in p.glob("*.json")}

            self.assertEqual(hashes(generated), hashes(expected))
