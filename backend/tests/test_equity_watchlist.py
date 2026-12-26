"""Checks for the ungraded joint snapshot. The public-input replay is optional."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts.equity_bear.watchlist import build, company, technical


def call(price, trend="bullish", strength="bullish"):
    return {"price": str(price), "trend": trend, "strength": strength}


class PendingTests(TestCase):
    def test_levels_are_for_next_session_not_today(self):
        result = technical(list(range(1, 51)), 0, call(50))
        self.assertEqual((result["sma20"], result["sma50"]), (40.5, 25.5))
        self.assertEqual((result["lower"], result["upper"]), (26, 41))
        for x, side in [(25.9, "bearish"), (26, "neutral"), (41, "neutral"), (41.1, "bullish")]:
            technical([*range(2, 51), x], (x/31 - 1)*100, call(x, side, "neutral"))

    def test_ties_and_gap_fail_closed(self):
        flat = [100.0]*50
        neutral = call(100, "neutral", "neutral")
        self.assertEqual(technical(flat, -2, neutral)["upper"], 100)
        self.assertEqual(technical(flat, 2, neutral)["relative"], -2)
        for bad in [flat[:-1], flat + flat, [0, *flat[1:]], [float("nan"), *flat[1:]], flat[:-1] + [95]]:
            with self.assertRaisesRegex(ValueError, "inconsistent_watchlist_prices"):
                technical(bad, 2, neutral)
        with self.assertRaisesRegex(ValueError, "technical_vote_mismatch"):
            technical(flat, 2.1, neutral)

    def test_cannot_expose_unknown_earnings_or_swap_issuer(self):
        row = dict(cik="0123456789", group="A", filed="2026-12-24",
                   financialDate="2026-12-24", signal="2026-12-24")
        def attempt(item):
            company(row, item, {}, {}, 0, ["2026-12-24"], "small", Path("."))
        with self.assertRaisesRegex(ValueError, "watchlist_identity"):
            attempt(dict(row, cik="0123456788"))
        with self.assertRaisesRegex(ValueError, "unavailable_filing"):
            attempt(row)
        row["financialDate"] = "2026-12-23"
        with self.assertRaisesRegex(ValueError, "unavailable_filing"):
            attempt(row)
        row["filed"] = "2026-12-22"
        with self.assertRaisesRegex(ValueError, "missing_watchlist_session"):
            attempt(row)

    @skipUnless(os.getenv("RICHMAN_RISK_ARCHIVE"), "requires both sealed public data sets")
    def test_both_public_snapshots_match_published_evidence(self):
        source = Path(os.environ["RICHMAN_RISK_ARCHIVE"])
        data = Path(__file__).resolve().parents[2] / "frontend/src/stocks/validation/data/pending.json"
        with TemporaryDirectory() as folder:
            out = Path(folder) / "result"
            build(source/"rawinputs", source/"study", out)
            self.assertEqual((out/"pending.json").read_bytes(), data.read_bytes())
