"""The cost exercise is a post-test decomposition of archived predictions."""

import csv
import gzip
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts.equity_oos.cost_scenarios import compound, decompose, make_view, net_change, read_days, render
from scripts.equity_oos.score_quality import save

DAY = "2022-01-10"


def example(cik="1", side="bearish", move=5):
    return dict(signal=DAY, horizon=20, entry="2022-01-11", exit="2022-02-08", cik=cik, move=move,
                dividendPct=1, spyMove=-2, spyDividendPct=0.5, original="neutral", fixed=side)


class CostScenarioTests(TestCase):
    def test_side_return_and_expenses(self):
        day = decompose(DAY, [example(), example("2", "bullish", 7), example("3", "neutral", -5)], "fixed")
        self.assertEqual(day["held"], 28)
        self.assertEqual(day["books"]["candidate"], [1, 2, 1])
        self.assertEqual(day["books"]["matched"], [7, 2, 0])
        self.assertAlmostEqual(net_change(day, "pool", 0, 0), 10 / 3)
        self.assertAlmostEqual(net_change(day, "candidate", 10, 3), 1 - .2 - 3 * 28 / 365 / 2)
        self.assertAlmostEqual(net_change(day, "matched", 10, 12), 6.8)
        self.assertAlmostEqual(net_change(day, "spy", 10, 12), -1.7)
        self.assertEqual(net_change(day, "original", 30, 12), 0)

    def test_corrupt_book_not_shown(self):
        for row in (example(), dict(example("2"), entry="2022-01-12"), dict(example("2"), spyMove=0),
                    dict(example("2"), signal="2022-01-11")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                decompose(DAY, [example(), row], "fixed")
        with self.assertRaisesRegex(ValueError, "invalid_dates"):
            decompose(DAY, [dict(example(), entry=DAY)], "fixed")

    def test_compounding_and_bad_data(self):
        self.assertAlmostEqual(compound([10, -10]), -1)
        for values in ([], [-100], [-101], [float("nan")], [float("inf")]):
            with self.assertRaisesRegex(ValueError, "invalid_wealth_path"):
                compound(values)

    def test_only_mature_twenty_day_positions_and_reconciliation(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "windows.csv.gz"
            with gzip.open(file, "wt", encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(example()))
                writer.writeheader()
                writer.writerows([example(), dict(example("2"), exit=""), dict(example(), horizon=5)])
            self.assertEqual(list(read_days(file)), [DAY])
            self.assertEqual(len(read_days(file)[DAY]), 1)
            summary = dict(calls=1, bear=1, bearHits=0, bearDays=1, bearRecallPct=0, accuracyPct=0, matchedLongPct=100)
            book = dict(first="2022-01-11", last="2022-02-08", original=dict(netPct=0), universe=dict(netPct=5.8),
                        candidate=dict(netPct=-6.2 - 3 * 28 / 365), candidateLong=dict(netPct=5.8),
                        spy=dict(netPct=-1.7), buyHoldPct=-1.7)
            report = dict(full=dict(days=1, eligible=1, issuers=1, candidate=summary), portfolio=book)
            self.assertEqual(make_view(file, report, "fixed")["one"], 1)
            summary["bear"] = 2
            with self.assertRaisesRegex(ValueError, "inconsistent_signals"):
                make_view(file, report, "fixed")
            book["spy"]["netPct"] = -2
            with self.assertRaisesRegex(ValueError, "portfolio_does_not_reconcile"):
                make_view(file, report, "fixed")

    @skipUnless(os.getenv("RICHMAN_EQUITY_OOS_DIR"), "requires the extracted public results archive")
    def test_public_results_round_trip(self):
        root = Path(os.environ["RICHMAN_EQUITY_OOS_DIR"])
        with TemporaryDirectory() as folder:
            out = Path(folder)
            save(root, out / "quality")
            for file in ("score-quality.csv", "score-quality.json"):
                self.assertEqual((root / "quality" / file).read_bytes(), (out / "quality" / file).read_bytes())
            render(root, out / "report")
            page = (out / "report/equity-review.html").read_text(encoding="utf-8")
            self.assertNotIn("__SEALED_RETURNS__", page)
            data = json.loads(page.split('id="returns">')[1].split("</script>")[0])
            self.assertEqual(len(data["large"]["days"]), 62)
            self.assertEqual(data["medium"]["bear"], 143)
            self.assertEqual(data["ranked"]["bear"], 1024)
            self.assertEqual(data["quality"]["unseen"]["windows"], 3413)
            with (out / "report/cost-scenarios.csv").open(encoding="utf-8-sig") as stream:
                rows = list(csv.reader(stream))[1:]
            self.assertEqual(len(rows), 12)
            self.assertEqual([round(float(rows[i][4]), 2) for i in (0, 2, 4, 6)], [43.92, 23.65, -12.87, -25.43])
            with self.assertRaises(FileExistsError):
                render(root, out / "report")
