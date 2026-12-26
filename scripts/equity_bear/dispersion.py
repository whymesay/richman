"""Secondary risk diagnostics on existing original-rule shorts. No selections or new portfolios."""

import argparse
import json
from collections import defaultdict
from datetime import date
from math import isclose
from pathlib import Path

import numpy as np

from backend.equity_dispersion import residual_volatility_pct
from scripts.equity_external.ceiling import short_ceiling
from scripts.equity_oos.panel import DAYS, digest
from scripts.equity_oos.score_quality import concordance

from .audit import prices, require, tables
from .publish import save
from .statistics import interval, ratio, resampled, sample_indices

DATES = [str(d) for d in DAYS]
POS = {day: i for i, day in enumerate(DATES)}
EVENTS = ("spike", "loss", "gain", "miss")


def estimate(day: str, tape: dict, spy: dict) -> float | None:
    i = POS[day]
    span = DATES[max(i-63, 0):i+1]
    if len(span) != 64 or any(d not in tape or d not in spy for d in span):
        return None
    return residual_volatility_pct([tape[d][1] for d in span], [spy[d][1] for d in span])


def observations(rows, waiting, base: Path, spy: dict):
    groups = defaultdict(list)
    for row in rows:
        if row["original"] == "bearish":
            groups[row["symbol"]].append(row)
    for row in waiting:
        groups[row["symbol"]].append(row)
    readings = {}
    for symbol, group in sorted(groups.items()):
        tape = prices(base/"market"/(symbol+".csv"))
        for row in group:
            day = row["signal"]
            key = symbol+day
            require(key not in readings, "repeated_short")
            require(isclose(tape[day][1], float(row["price"]), rel_tol=1e-9), "unaligned_risk_prices")
            value = estimate(day, tape, spy)
            if "idio63" in row:
                known = row["idio63"]
                require((not known and value is None) or (
                    known and value is not None and isclose(value, 100*float(known), abs_tol=1e-8)
                ), "different_annual_volatility")
            readings[key] = value
    return readings


def summarize(rows: list, paths: dict, readings: dict, days: list):
    events = defaultdict(list)
    n = skipped = 0
    for row in rows:
        if row["original"] != "bearish":
            continue
        n += 1
        key = row["symbol"] + row["signal"]
        require(row["status"] == "complete" and row["signal"] in days, "incomplete_risk_observation")
        value = readings[key]
        if value is None:
            skipped += 1
            continue
        held = (date.fromisoformat(row["exit"]) - date.fromisoformat(row["entry"])).days
        move = float(row["move"])
        pnl = -move - float(row["dividendPct"]) - .2 - 3 * held / 365
        flags = (paths[key][0] >= 10, pnl <= -10, pnl >= 10, move >= 0)
        events[row["signal"]].append((value, flags))
    indices = sample_indices(len(days), 3, 10000)
    result = {}
    for i, label in enumerate(EVENTS):
        pairs = []
        count = 0
        for day in days:
            alerts = [flags[i] for _, flags in events[day]]
            count += sum(alerts)
            pairs.append(concordance([s for s, _ in events[day]], alerts))
        values = np.asarray(pairs, dtype=float)
        valid = np.isfinite(values)
        area = ratio(resampled(np.nan_to_num(values), indices), resampled(valid.astype(float), indices))
        result[label] = {"n": count, "dates": int(valid.sum()), **interval(area, 8)}
    return {"n": n, "missing": skipped, "days": len(days), "events": result}


def project(root: Path, archive: Path, out: Path):
    spy = prices(root/"large/market/SPY.csv")
    overview = {}
    samples = {}
    for key, folder in (("small", archive), ("iwm", archive/"external")):
        other = key == "iwm"
        source = root/("external" if other else "small")
        records = folder/"results/outcomes.csv.gz"
        report = json.loads((folder/"results/report.json").read_bytes())
        snapshot = folder/("next" if other else "results")/"waiting.csv.gz"
        meta = json.loads((folder/"next/seal.json").read_bytes()) if other else report
        require(digest(records) == report["outcomeSha"] and digest(snapshot) == meta["snapshotSha"], "changed_result")
        paths = json.loads((folder/"web/paths.json").read_bytes())
        rows = list(tables(records))
        future = list(tables(snapshot))
        active = [r for r in rows if r["signal"] not in report["gapDates"]]
        days = sorted({r["signal"] for r in active})
        expected = json.loads((folder/"audit.json").read_bytes())
        require(len(days) == expected["completeDates"], "missing_risk_days")
        values = observations(active, future, source, spy)
        overview[key] = summarize(active, paths, values, days)
        samples[key] = {k: round(v, 10) if v is not None else None for k, v in values.items()}
        if other:
            overview["limit"] = short_ceiling(rows, report["costs"]["base"])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    save(out, "exposure", overview)
    save(out, "readings", samples)
    print("Reviewed original shorts and future observations", {k: len(v) for k, v in samples.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("inputs", "archive", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    project(args.inputs, args.archive, args.output)
