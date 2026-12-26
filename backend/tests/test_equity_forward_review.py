"""A single prospective period can be checked exactly once per output. No calls before maturity."""

import csv
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import pandas as pd

from backend.equity_history import sessions
from scripts.equity_oos import forward_check, forward_review
from scripts.equity_oos.evaluate import read_panel
from scripts.equity_oos.forward_check import SPY_AT_SIGNAL, WINDOW
from scripts.equity_oos.forward_review import dividend_pct, run
from scripts.equity_oos.panel import digest

DELAYED = datetime(2027, 1, 26, 21, 19, tzinfo=UTC)
READY = datetime(2027, 1, 26, 21, 20, tzinfo=UTC)


def bars(symbol):
    close = dict(SPY=102, TEST=90, ALT=110)[symbol]
    data = []
    for i, day in enumerate(WINDOW):
        price = close if i else SPY_AT_SIGNAL if symbol == "SPY" else 100
        data.append([day, 100, max(110, price), min(90, price), price, 100, 5 if i == 1 else 1 if i == 20 else 0, 0])
    return data


FIELDS = ["Date", "Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"]


def emit(file, symbol):
    with file.open("x") as out:
        csv.writer(out).writerows([FIELDS, *bars(symbol)])


class ForecastReviewTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.snapshot = self.root / "current.csv.gz"
        self.dest = self.root / "out"
        pd.DataFrame([dict(symbol="TEST", cik="0000000001", signal=str(WINDOW[0]), price=100, original="bearish",
                           candidate="bullish", score=.4),
                      dict(symbol="ALT", cik="0000000002", signal=str(WINDOW[0]), price=100, original="bullish",
                           candidate="neutral", score=.45)]).to_csv(self.snapshot, index=False)
        checksum = patch("scripts.equity_oos.forward_check.SNAPSHOT_SHA", digest(self.snapshot))
        checksum.start()
        self.addCleanup(checksum.stop)

    def test_pending_and_tampering_never_reach_download(self):
        with patch("scripts.equity_oos.forward_review.fetch") as fetch:
            report = run(self.snapshot, self.dest, DELAYED, download=True)
            self.assertEqual(report["state"], "waiting")
            self.assertFalse(self.dest.exists())
            self.snapshot.write_text("invalid")
            with self.assertRaisesRegex(ValueError, "snapshot_changed"):
                run(self.snapshot, self.dest, READY, download=True)
            fetch.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_after_delay_charge_costs_and_only_post_entry_dividends(self):
        for key in ("TEST", "ALT", "SPY"):
            emit(self.root / (key + ".csv"), key)
        report = run(self.snapshot, self.dest, READY, market=self.root)
        self.assertEqual(report["state"], "complete")
        self.assertEqual(report["conflicts"]["down"], 1)
        self.assertEqual(report["accuracy"]["original"]["bearHits"], 1)
        self.assertIsNone(report["accuracy"]["candidate"]["bearPrecisionPct"])
        p = report["portfolioPct"]
        self.assertAlmostEqual(p["candidate"], -9.2)
        self.assertAlmostEqual(p["original"], 9.8 - 3 * 29 / 365 / 2)
        self.assertAlmostEqual(p["spy"], 2.8)
        self.assertAlmostEqual(p["universe"], .8)
        self.assertEqual(len(report["priceSha"]), 3)
        self.assertIn("无看空", (self.dest / "review.md").read_text())
        self.assertEqual(json.loads((self.dest / "review.json").read_text()), report)
        with self.assertRaises(FileExistsError):
            run(self.snapshot, self.dest, READY, market=self.root)

    def test_missing_ticker_or_distribution_prevents_survivor_return(self):
        for key in ("SPY", "TEST"):
            emit(self.root / (key + ".csv"), key)
        report = run(self.snapshot, self.dest, READY, market=self.root)
        self.assertEqual(report["state"], "incomplete")
        self.assertIsNone(report["portfolioPct"])
        tape = self.root / "ALT.csv"
        emit(tape, "ALT")
        tape.write_text(tape.read_text().replace("Dividends", "Unknown"))
        self.assertIsNone(dividend_pct(tape))
        second = run(self.snapshot, self.root / "other", READY, market=self.root)
        self.assertEqual(second["state"], "missingDividends")
        self.assertIsNone(second["portfolioPct"])
        self.assertEqual(second["unknownCash"], ["ALT"])

    def test_yahoo_daily_identity_and_replay(self):
        with patch("yfinance.Ticker") as ticker, patch("scripts.equity_oos.forward_review.time.sleep"):
            def provider(symbol):
                item = type("Issuer", (), {})()
                item.history_metadata = {"symbol": symbol, "instrumentType": "ETF" if symbol == "SPY" else "EQUITY",
                                         "currency": "USD", "exchangeTimezoneName": "America/New_York"}

                def history(**kwargs):
                    self.assertEqual(kwargs["start"], "2026-12-24")
                    self.assertEqual(kwargs["end"], "2027-01-27")
                    self.assertTrue(kwargs["actions"])
                    self.assertFalse(kwargs["auto_adjust"])
                    return pd.DataFrame(bars(symbol), columns=FIELDS).set_index("Date")

                item.history = history
                return item

            ticker.side_effect = provider
            report = run(self.snapshot, self.dest, READY, download=True)
            self.assertEqual(report["state"], "complete")
            self.assertEqual([a.args[0] for a in ticker.call_args_list], ["SPY", "TEST", "ALT"])
        replay = run(self.snapshot, self.root / "offline", READY, market=self.dest / "market")
        self.assertEqual(replay["priceSha"], report["priceSha"])
        self.assertEqual(replay["portfolioPct"], report["portfolioPct"])

    def test_wrong_benchmark_identity_stops_public_requests(self):
        with patch("yfinance.Ticker") as ticker:
            ticker.return_value.history.return_value = pd.DataFrame(bars("SPY"), columns=FIELDS)
            ticker.return_value.history_metadata = dict(symbol="OTHER", instrumentType="ETF", currency="USD",
                                                         exchangeTimezoneName="America/New_York")
            report = run(self.snapshot, self.dest, READY, download=True)
            self.assertEqual(ticker.call_count, 1)
            self.assertEqual(report["fetchErrors"], {"SPY": "ValueError"})
            self.assertEqual(report["state"], "incomplete")
            self.assertIsNone(report["portfolioPct"])


@skipUnless(os.getenv("RICHMAN_EQUITY_OOS_DIR") and os.getenv("RICHMAN_EQUITY_PUBLIC_INPUTS_DIR"),
            "requires extracted results and large-cap daily archives")
class RealForwardReplayTest(TestCase):
    def test_single_date_replay_reconciles_all_six_books_from_quotes(self):
        """Copy only the contemporaneous forecast and the next 20 days. Never use a later price as the label."""
        evaluation = Path(os.environ["RICHMAN_EQUITY_OOS_DIR"]) / "evaluation"
        source = Path(os.environ["RICHMAN_EQUITY_PUBLIC_INPUTS_DIR"]) / "market"
        history = read_panel(evaluation / "windows.csv.gz")
        expected = read_panel(evaluation / "daily.csv").set_index("signal")
        calendar = sessions(2026)
        for signal in ("2024-02-06", "2026-11-19"):
            with self.subTest(signal=signal), TemporaryDirectory() as temp:
                anchor = date.fromisoformat(signal)
                start = calendar.index(anchor)
                window = calendar[start:start + 21]
                folder = Path(temp)
                snapshot = folder / "signals.csv.gz"
                cols = ["symbol", "cik", "price", "signal", "original", "candidate", "score"]
                subset = history[(history.horizon == 20) & (history.signal == signal)][cols].copy()
                for symbol in ["SPY", *subset.symbol]:
                    with (source / (symbol + ".csv")).open(encoding="utf-8-sig") as src:
                        header = next(src)
                        rows = [row for row in src if signal <= row[:10] <= str(window[-1])]
                    self.assertEqual(len(rows), 21)
                    (folder / (symbol + ".csv")).write_text(header + "".join(rows))
                if signal == "2024-02-06":
                    # A retrospective tape already divides the Feb 6 close by four.
                    # Simulate the pre-split units a contemporary snapshot would have stored.
                    # The score, direction, prices used for returns and reference P&L stay frozen.
                    coo = read_panel(folder / "COO.csv")
                    self.assertEqual(coo.loc[coo.Date.str.startswith("2024-02-20"), "Stock Splits"].item(), 4)
                    subset.loc[subset.symbol.eq("COO"), "price"] *= 4
                subset.to_csv(snapshot, index=False)
                price = read_panel(folder / "SPY.csv").Close.iloc[0]
                with (patch.multiple(forward_check, SNAPSHOT_SHA=digest(snapshot), THROUGH=anchor,
                                     SPY_AT_SIGNAL=price, WINDOW=window),
                      patch.multiple(forward_review, THROUGH=anchor, WINDOW=window)):
                    comparison = run(snapshot, folder / "check", datetime(2026, 12, 26, tzinfo=UTC), market=folder)
                detail = read_panel(folder / "check/detail/forward.csv")
                self.assertEqual(comparison["state"], "complete",
                                 detail.loc[detail.status != "complete", ["symbol", "status"]].to_dict("records"))
                self.assertEqual(comparison["accuracy"]["eligible"], expected.loc[signal, "n"])
                for key in ("candidate", "original"):
                    self.assertEqual(comparison["accuracy"][key]["bearHits"], expected.loc[signal, key + "Win"])
                for key, pct in comparison["portfolioPct"].items():
                    self.assertAlmostEqual(pct, expected.loc[signal, key], places=9)
