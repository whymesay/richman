"""The next trading window stays separate and ungraded until the final exchange close."""

import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import pandas as pd

from backend.tests.test_equity_forward_review import DELAYED, FIELDS, READY, bars
from scripts.equity_bear import forward
from scripts.equity_bear.forward import grade, review


class ForwardCheck(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.frozen = pd.DataFrame([
            dict(symbol="TEST", cik="0000000001", group="A", score=-.1, price=100., signal="2026-12-24",
                 original="bullish", candidate="bearish"),
            dict(symbol="ALT", cik="0000000002", group="A", score=-.2, price=100., signal="2026-12-24",
                 original="bearish", candidate="bullish"),
        ])
        for key in ("SPY", "IJR", "TEST", "ALT"):
            table = bars("SPY" if key == "IJR" else key)
            if key == "IJR":
                table[0][4] = forward.ETFS[key]
            with (self.root/(key+".csv")).open("x", newline="") as f:
                csv.writer(f).writerows([FIELDS, *table])

    def test_never_fetch_before_completed_close_even_when_prices_exist(self):
        with patch.object(forward, "locked", return_value=self.frozen), patch.object(forward, "retrieve") as request:
            output = self.root / "pending"
            self.assertEqual(review(self.root, output, DELAYED)["state"], "waiting")
            request.assert_not_called()
            self.assertFalse(output.exists())

    def test_offline_grading_includes_cash_borrow_and_two_benchmarks(self):
        with patch.object(forward, "locked", return_value=self.frozen), patch.object(forward, "retrieve") as request:
            result = review(self.root, self.root / "ready", READY, self.root)
            request.assert_not_called()
        self.assertEqual(result["state"], "complete")
        self.assertAlmostEqual(result["netPct"]["spy"], 2.8)
        self.assertAlmostEqual(result["netPct"]["ijr"], 2.8)
        self.assertAlmostEqual(result["netPct"]["candidate"], 10-.2-3*29/365/2)
        self.assertEqual(result["summary"]["candidate"]["hits"], 2)
        self.assertEqual(result["bounds"]["original"]["bear"]["hits"], 0)
        self.assertEqual(grade(self.root / "TEST.csv", "TEST", 120., READY)["status"], "revised")

    def test_one_missing_blocks_all_books_without_hiding_calls(self):
        with patch.object(forward, "locked", return_value=self.frozen):
            (self.root / "ALT.csv").unlink()
            result = review(self.root, self.root / "partial", READY, self.root)
        self.assertEqual(result["state"], "incomplete")
        self.assertIsNone(result["netPct"])
        self.assertEqual(result["bounds"]["original"]["bear"]["unknown"], 1)
        self.assertEqual(result["bounds"]["candidate"]["all"]["n"], 2)

    def test_fail_closed_on_changed_input(self):
        with self.assertRaisesRegex(ValueError, "changed_breadth_snapshot"):
            review(self.root/"TEST.csv", self.root/"result", READY)

    @skipUnless(os.environ.get("RICHMAN_BREADTH_ARCHIVE"), "optional archived forecasts")
    def test_real_seal_before_maturity(self):
        archive = Path(os.environ["RICHMAN_BREADTH_ARCHIVE"])
        with patch.object(forward, "retrieve") as retrieve:
            result = review(archive/"results/waiting.csv.gz", self.root/"unused", DELAYED)
            retrieve.assert_not_called()
        self.assertEqual((result["state"], result["n"]), ("waiting", 196))
