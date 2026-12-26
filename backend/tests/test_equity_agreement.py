"""Post hoc summaries must preserve the historical direction, entry, dividends and fees."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts.equity_bear.agreement import build, group


class AgreementTests(TestCase):
    def test_profit_and_direction_and_whole_gaps(self):
        row = dict(signal="2025-02-01", entry="2025-02-03", exit="2025-02-28", status="complete",
                   cik="a", original="bearish", fixed="bearish", move="-.5", dividendPct=".4")
        trials = [
            row, dict(row, cik="b", fixed="neutral", move="-6"),
            dict(row, cik="c", fixed="bullish", move="20"),
            dict(row, cik="d", original="bullish"), dict(row, signal="2025-01-29", cik="e"),
            dict(row, signal="2025-01-29", status="missing", cik="f"),
        ]
        total, both, neutral, opposite = group(trials, "fixed", {"2025-01-29"})
        self.assertEqual((total["calls"], total["hit"], total["profit"], total["loss10"]), (3, 2, 1, 1))
        self.assertEqual((both["hit"], both["profit"]), (1, 0))
        self.assertAlmostEqual(both["mean"], .5 - .4 - .2 - 3 * 25 / 365)
        self.assertEqual((neutral["winningYears"], opposite["winningYears"]), (1, 0))

    def test_reject_duplicates_and_unpriced_rows(self):
        row = dict(signal="2025-02-01", entry="2025-02-03", exit="2025-02-28", status="complete",
                   cik="a", original="bearish", fixed="bearish", move="-.5", dividendPct="0")
        with self.assertRaisesRegex(ValueError, "duplicate_observation"):
            group([row, row], "fixed", set())
        with self.assertRaisesRegex(ValueError, "invalid_settlement"):
            group([dict(row, move="nan")], "fixed", set())
        with self.assertRaisesRegex(ValueError, "invalid_comparison"):
            group([dict(row, status="missing")], "fixed", set())
        self.assertIsNone(group([], "fixed", set())[0]["mean"])

    @skipUnless(os.getenv("RICHMAN_RISK_ARCHIVE"), "requires the two completed public studies")
    def test_verifies_archived_groups(self):
        root = Path(os.environ["RICHMAN_RISK_ARCHIVE"]) / "study"
        data = Path(__file__).resolve().parents[2] / "frontend/src/stocks/validation/data/agreement.json"
        with TemporaryDirectory() as directory:
            build(root, Path(directory))
            self.assertEqual((Path(directory)/"agreement.json").read_bytes(), data.read_bytes())
