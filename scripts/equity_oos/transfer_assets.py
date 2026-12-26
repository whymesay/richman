"""Publish a separate replication report and only the short cases needed for the review tab."""

import argparse
import json
from pathlib import Path

import pandas as pd

from backend.equity_experiment import MODEL_SHA

from .diagnostics import attach_costs, short_summary
from .evaluate import read_panel
from .panel import digest
from .publish import _filing, write_asset
from .transfer import SECOND, rank_sides, roster_hash


def publish(sample: Path, results: Path, output: Path) -> None:
    report = json.loads((results / "transfer.json").read_text())
    inputs = json.loads((sample / "inputs.json").read_text())
    issuers = inputs["issuers"]
    if (report["modelSha"] != MODEL_SHA or report["sampleSha"] != digest(sample / "external.csv.gz")
            or report["passed"] != all(report["gates"].values()) or roster_hash(issuers) != SECOND):
        raise ValueError("external_asset_mismatch")
    data = read_panel(results / "predictions.csv.gz")
    if not (data.ranked == rank_sides(data)).all():
        raise ValueError("inconsistent_ranks")
    labeled = data[data.exit != ""].copy()
    for field in ("dividendPct", "move", "spyMove"):
        labeled[field] = pd.to_numeric(labeled[field])
    labeled = attach_costs(labeled)
    strategies = ["original", "fixed", "ranked"]
    cases = labeled[labeled[strategies].eq("bearish").any(axis=1)]
    counts = labeled.cik.value_counts()
    roster = [
        {"symbol": r["symbol"], "cik": r["cik"], "name": r["name"], "status": r["status"],
         "n": int(counts.get(r["cik"], 0)), "former": all(q[1] for q in r["membership"])}
        for r in issuers
    ]
    rows = [[r.symbol, r.signal, r.entry, r.exit, r.original, r.fixed, r.ranked,
             round(r.score * 100, 4), round(r.move, 7), round(r.spyMove, 7), round(r.shortNet, 7),
             round(r.dividendPct, 7), round(r.borrowAndFees, 7), _filing(r.accession), r.filed]
            for r in cases.sort_values(["signal", "symbol"], ascending=[False, True]).itertuples(index=False)]
    report["shorts"] = {}
    for i, key in enumerate(strategies):
        group = "fixed" if key == "original" else key
        stats = report[group]["full"]["original" if key == "original" else "candidate"]
        summary = short_summary(labeled, key)
        if (sum(r[4 + i] == "bearish" and r[8] < 0 for r in rows) != stats["bearHits"]
                or summary["cases"] != stats["bear"] or len(labeled) != report[group]["full"]["eligible"]):
            raise ValueError("inconsistent_external_cases")
        report["shorts"][key] = summary
    output.mkdir(exist_ok=False, mode=0o700, parents=True)
    write_asset(output / "transfer.json", report)
    write_asset(output / "transferCases.json", {"companies": roster, "rows": rows})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("sample", "results", "destination"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    publish(args.sample, args.results, args.destination)


if __name__ == "__main__":
    main()
