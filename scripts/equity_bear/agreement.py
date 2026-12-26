"""Post-settlement descriptive cross-tab. Never read by the signal or selection modules."""

import argparse
import json
from datetime import date
from math import isfinite
from pathlib import Path
from statistics import fmean

from .audit import require, tables
from .publish import save

SIDES = ("bearish", "neutral", "bullish")


def observation(row, fixed):
    require(row["status"] == "complete" and row[fixed] in SIDES, "invalid_comparison")
    signal, entry, exit_day = (date.fromisoformat(row[k]) for k in ("signal", "entry", "exit"))
    move, dividend = float(row["move"]), float(row["dividendPct"])
    require(signal < entry < exit_day and isfinite(move) and isfinite(dividend), "invalid_settlement")
    net = -move - dividend - .2 - 3 * (exit_day - entry).days / 365
    return {"day": row["signal"], "issuer": row["cik"], "other": row[fixed], "move": move, "net": net}


def summarize(rows, key):
    chosen = [r for r in rows if key == "all" or r["other"] == key]
    years = sorted({r["day"][:4] for r in chosen})
    return {
        "fixed": key, "calls": len(chosen), "issuers": len({r["issuer"] for r in chosen}),
        "dates": len({r["day"] for r in chosen}), "years": len(years),
        "winningYears": sum(fmean(r["net"] for r in chosen if r["day"].startswith(y)) > 0 for y in years),
        "hit": sum(r["move"] < 0 for r in chosen), "profit": sum(r["net"] > 0 for r in chosen),
        "loss10": sum(r["net"] <= -10 for r in chosen),
        "mean": fmean(r["net"] for r in chosen) if chosen else None,
    }


def group(data, fixed, gaps):
    observations = [observation(r, fixed) for r in data if r["signal"] not in gaps and r["original"] == "bearish"]
    require(len(observations) == len({(r["day"], r["issuer"]) for r in observations}), "duplicate_observation")
    summary = [summarize(observations, key) for key in ("all", *SIDES)]
    for field in ("calls", "hit", "profit", "loss10"):
        require(summary[0][field] == sum(r[field] for r in summary[1:]), "group_mismatch")
    return summary


def build(archive: Path, output: Path):
    result = {}
    for sample, source, filename, method in (("small", archive, "summary", "candidate"),
                                             ("iwm", archive/"external", "overview", "fixed")):
        report = json.loads((source/"web"/(filename+".json")).read_bytes())
        data = list(tables(source/"results/outcomes.csv.gz"))
        gaps = sorted({r["signal"] for r in data if r["status"] != "complete"})
        require(gaps == sorted(report["gapDates"]), "unexpected_missing_period")
        records = group(data, method, gaps)
        require(records[0]["calls"] == (1430 if sample == "small" else 991), "changed_original_short_count")
        result[sample] = records
    save(output, "agreement", result)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    build(args.archive, args.output)
