"""Prospective snapshot grading never uses a partial return or replaces prior forecasts."""

import csv
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from scripts.equity_oos.forward_check import SPY_AT_SIGNAL, WINDOW, assess, check_prices
from scripts.equity_oos.panel import digest

BEFORE_CLOSE = datetime(2027, 1, 26, 20, 59, tzinfo=UTC)
SETTLED = datetime(2027, 1, 27, 11, tzinfo=UTC)


def tape(path: Path, skip=-1, ratio=1, price=100):
    with path.open("w") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Date", "Open", "High", "Low", "Close", "Volume", "Stock Splits"])
        for i, day in enumerate(WINDOW):
            if i != skip:
                writer.writerow([day, 100, max(price, 110), min(price, 30),
                                 price if i == 0 else 90, 100, ratio if ratio != 1 and i == 11 else 0])


class ProspectiveTest(TestCase):
    def test_holiday_entry_and_horizon(self):
        self.assertEqual(len(WINDOW), 21)
        self.assertEqual([str(WINDOW[i]) for i in (0, 1, 20)], ["2026-12-24", "2026-12-28", "2027-01-26"])

    def test_unexplained_anchor_change_and_missing_sessions(self):
        with TemporaryDirectory() as temp:
            file = Path(temp) / "FAKE.csv"
            self.assertEqual(check_prices(file, "FAKE", 100, SETTLED), ("missing", None))
            tape(file, skip=15)
            self.assertEqual(check_prices(file, "FAKE", 100, SETTLED), ("missing", None))
            tape(file, price=50)
            self.assertEqual(check_prices(file, "FAKE", 100, SETTLED), ("revised", None))
            tape(file, price=50, ratio=2)
            state, change = check_prices(file, "FAKE", 100, SETTLED)
            self.assertEqual(state, "complete")
            self.assertAlmostEqual(change, -10)
            file.write_text("Date\ninvalid\n")
            self.assertEqual(check_prices(file, "FAKE", 100, SETTLED), ("invalid", None))

    def test_replay_with_complete_future_tape_ignores_it_until_close(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "current.csv.gz"
            pd.DataFrame([{"symbol": "FAKE", "cik": "0000000001", "signal": str(WINDOW[0]), "price": 100,
                           "original": "bullish", "candidate": "bearish", "score": .6}]).to_csv(snapshot, index=False)
            tape(root / "FAKE.csv")
            tape(root / "SPY.csv", price=SPY_AT_SIGNAL)
            with patch("scripts.equity_oos.forward_check.SNAPSHOT_SHA", digest(snapshot)):
                assess(snapshot, root, root / "future", BEFORE_CLOSE)
                pending = json.loads((root / "future/forward.json").read_text())
                self.assertIsNone(pending["observed"])
                self.assertEqual(pending["coverage"], {"waiting": 1})
                assess(snapshot, root, root / "now", SETTLED)
                stats = json.loads((root / "now/forward.json").read_text())["observed"]
                self.assertEqual(stats["candidate"]["bearHits"], 1)
                self.assertEqual(stats["original"]["hits"], 0)
                tape(root / "SPY.csv", skip=10)
                assess(snapshot, root, root / "bad", SETTLED)
                self.assertIsNone(json.loads((root / "bad/forward.json").read_text())["observed"])
                snapshot.write_bytes(b"edited")
                with self.assertRaisesRegex(ValueError, "snapshot_changed"):
                    assess(snapshot, root, root / "edited", SETTLED)
