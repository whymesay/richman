"""Browser export and optional, offline archive checks for the fixed breadth experiment."""

import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts.equity_bear.factors import BLOCKS, FACTORS
from scripts.equity_bear.panel import GAPS, PROTOCOL, read_ledger
from scripts.equity_bear.prepare import trim
from scripts.equity_bear.publish import VOTES, decisions, publish
from scripts.equity_bear.settle import unseal
from scripts.equity_oos.panel import THROUGH, digest

BUNDLE = os.environ.get("RICHMAN_BREADTH_ARCHIVE")


def example():
    return {
        "symbol": "TEST", "cik": "0000000123", "signal": "2025-04-01", "original": "neutral",
        "candidate": "bearish", "group": "A", "score": "0.31", "filed": "2025-03-15",
        "accession": "10-K · 0000000123-25-000001", "annualFiled": "", "annualRef": "",
        "price": "10", "growth": "1.5", "multiple": "40", "rank": "99", "settlement": "2025-03-14",
        "interestStatus": "absent", "borrowSymbol": "", **dict.fromkeys(VOTES, "neutral"),
        **dict.fromkeys(FACTORS, ""), **{k+"Contribution": "0" for k in BLOCKS},
    }


class BreadthExport(TestCase):
    def test_no_volume_split_strictly_before_long_warmup_only(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            header = b"Date,Stock Splits,Volume\n"
            gap = b"2015-04-27,0.1,0\n"
            tail = b"2017-05-01,0.0,300\n" * 1188
            src, dst = root / "raw", root / "derived"
            src.write_bytes(header + gap + tail)
            with self.assertRaisesRegex(ValueError, "unexpected_split_gap"):
                trim(src, dst, "2015-04-27", "2015-04-27")
            with self.assertRaisesRegex(ValueError, "insufficient_presample"):
                trim(src, dst, "2016-04-27", "2015-04-27")
            result = trim(src, dst, "2021-01-01", "2015-04-27")
            self.assertEqual(result["warmup"], 1188)
            self.assertEqual(src.read_bytes(), header + gap + tail)
            self.assertEqual(dst.read_bytes(), header + tail)

    def test_historical_union_preserves_all_gaps_and_group_ranks(self):
        bear = dict(example(), status="complete", move="3", dividendPct=".3", entry="2025-04-02", exit="2025-05-01")
        neutral = dict(bear, score=".32", cik="0000000124", symbol="ZZ", candidate="neutral")
        gap = dict(neutral, status="missing", move="", dividendPct="", symbol="H", cik="0000000125")
        rows = decisions([bear, neutral, gap])
        self.assertEqual([r[0] for r in rows], ["H", "TEST"])
        self.assertEqual(rows[1][5:7], [3, 3])
        self.assertEqual(rows[1][8], "0000000123-25-000001")
        self.assertEqual(len(rows[1]), 35)
        self.assertIsNone(rows[0][25])
        self.assertIsNone(rows[0][31])
        self.assertAlmostEqual(rows[1][31], -3 - .3 - .2 - 3*29/365)

    def test_all_pending_including_neutrals_have_no_returns(self):
        rows = decisions([example(), dict(example(), candidate="neutral", cik="0000000124")])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row[23:] == [None] * 12 for row in rows))


@skipUnless(BUNDLE, "optional breadth-v3 validation archive")
class RealBreadthArchive(TestCase):
    def test_sealed_no_leakage_and_daily_quotas(self):
        base = Path(BUNDLE)
        folder = base / "ledger"
        small, si = base / "prepared", base / "si"
        spy, ijr = base / "large/market/SPY.csv", small / "market/IJR.csv"
        rows, entries, seal = unseal(folder, small, si, spy, ijr, False)
        self.assertEqual((len(entries), seal["protocolSha"], seal["gapSha"]), (674, PROTOCOL, GAPS))
        self.assertFalse({"open", "move", "exit", "dividendPct", "status"}.intersection(rows))
        self.assertEqual(rows.groupby(["signal", "group"]).ngroups, 146)
        result = base / "results"
        report = json.loads((result / "report.json").read_bytes())
        self.assertEqual(report["ledgerSha"], digest(folder / "predictions.csv.gz"))
        self.assertEqual(report["snapshotSha"], digest(result / "waiting.csv.gz"))
        self.assertEqual(report["outcomeSha"], digest(result / "outcomes.csv.gz"))
        self.assertTrue(report["cover"]["matched"])
        self.assertEqual(len(report["cover"]["quotas"]), 144)
        wait = read_ledger(result / "waiting.csv.gz")
        settled = read_ledger(result / "outcomes.csv.gz")
        self.assertEqual(set(wait.signal), {str(THROUGH)})
        self.assertTrue((settled.exit <= str(THROUGH)).all())
        self.assertEqual(len(wait) + len(settled), len(rows))
        self.assertEqual(report["passed"], not report["diagnosticOnly"] and all(report["gates"]["direction"].values())
                         and all(report["gates"]["returns"].values()))

    def test_wrong_ledger_rejected_before_scoring(self):
        base = Path(BUNDLE)
        with TemporaryDirectory() as temp:
            target = Path(temp) / "copy"
            shutil.copytree(base / "ledger", target)
            (target / "predictions.csv.gz").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "changed_forecast_seal"):
                unseal(target, base / "prepared", base / "si", base / "large/market/SPY.csv",
                       base / "prepared/market/IJR.csv", False)

    def test_publication_replays_byte_for_byte(self):
        with TemporaryDirectory() as temp:
            target = Path(temp) / "public"
            publish(Path(BUNDLE), target)
            baseline = Path(__file__).resolve().parents[2] / "frontend/src/stocks/validation/data/breadth"
            self.assertEqual({p.name: digest(p) for p in target.iterdir()},
                             {p.name: digest(p) for p in baseline.glob("*.json")})
