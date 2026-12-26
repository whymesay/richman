"""Prepare read-only web assets from a verified test, excluding private or production research records."""

import argparse
import json
from collections import defaultdict
from datetime import date
from math import isclose
from pathlib import Path

from scripts.equity_bear.panel import read_ledger
from scripts.equity_bear.path_risk import after_entry
from scripts.equity_bear.publish import contributions, read, save
from scripts.equity_bear.statistics import cumulate
from scripts.equity_oos.panel import digest

from .metrics import PORTFOLIOS, SCENARIOS, books
from .model import ADDED, PLAN, RULE, check_plan
from .panel import STRATEGIES
from .snapshot import verify

CURVES = ("yearly", "fixed", "original", "spy", "ijr", "iwm")


def cases(rows):
    # Compact arrays keep the optional, lazy-loaded case files small. Named fields are restored by the UI.
    sections = defaultdict(list)
    for row in rows:
        if row["status"] == "complete" and not any(row[k] == "bearish" for k in STRATEGIES):
            continue
        move, net = None, None
        if row["status"] == "complete":
            move = float(row["move"])
            duration = (date.fromisoformat(row["exit"])-date.fromisoformat(row["entry"])).days
            net = -move - float(row["dividendPct"]) - .2 - 3*duration/365
        details = [
            row["symbol"], row["signal"], *(row[name] for name in STRATEGIES),
            move, float(row["spyMove"]), float(row["iwmMove"]), net, row["entry"], row["exit"],
            row["filed"], row["accession"].split()[-1], row["holdingFiled"], row["holdingRef"],
            float(row["anchorDifferencePct"]), row["settlement"], row["earlierBatch"],
            *[float(row[k]) if row[k] else None for k in ADDED],
            *[float(row[k+"Contribution"]) for k in ADDED], float(row["yearlyScore"]),
            row["beforeReport"], row["afterReport"], row["holdingEnd"], row["missingDays"],
        ]
        sections[row["signal"][:4]].append([round(v, 10) if isinstance(v, float) else v for v in details])
    return sections


def curves(output, frame):
    ends = dict(zip(frame.signal, frame.exit, strict=True))
    active = frame[~frame.signal.isin(output["gapDates"])]
    if len(active) != output["all"]["eligible"]:
        raise ValueError("wrong_diagnostic_population")
    output.update(curves={}, risk={}, contributions={})
    for name in ("fixed", "yearly"):
        both = contributions(active.assign(candidate=active[name]))
        output["contributions"]["original"] = both["original"]
        output["contributions"][name] = both["candidate"]
    for cost, (fee, borrow) in SCENARIOS.items():
        period = books(active, fee, borrow)
        risk = {}
        for key in PORTFOLIOS:
            stats = cumulate(period[key])
            if not isclose(stats["netPct"], output["costs"][cost][key], abs_tol=1e-9):
                raise ValueError("net_curve_mismatch")
            risk[key] = stats["drawdownPct"]
        wealth = dict.fromkeys(CURVES, 1.)
        points = []
        for day in sorted(ends):
            if day not in output["gapDates"]:
                for k in wealth:
                    wealth[k] *= 1+float(period.loc[day, k])/100
            points.append([ends[day], *[round(100*(wealth[k]-1), 8) for k in CURVES]])
        output["risk"][cost] = risk
        output["curves"][cost] = points


def publish(x: Path, output: Path):
    check_plan()
    report = json.loads((x / "results/report.json").read_bytes())
    seal = json.loads((x / "ledger/seal.json").read_bytes())
    check = json.loads((x / "audit.json").read_bytes())
    training = json.loads((x / "train/seal.json").read_bytes())
    records = x / "results/outcomes.csv.gz"
    firms = x / "ledger/companies.json"
    c = report["cover"]
    if (report["rule"] != RULE or report["promoted"] or report["protocolSha"] != PLAN or not c["matched"]
            or not check["matched"] or check["forecasts"] != c["eligible"] or check["issuers"] != c["issuers"]
            or check["completeDates"] != c["completeDates"] or not c["completeDates"]
            or check["cohortDates"] != len(c["quotas"]) or len(check["gaps"]) != c["missing"]
            or digest(firms) != seal["companies"] or digest(records) != report["outcomeSha"]
            or seal["ledger"] != digest(x / "ledger/predictions.csv.gz") or seal["ledger"] != report["ledgerSha"]
            or seal["modelSha"] != digest(x / "train/seal.json") or training["models"] != digest(x / "train/models.json")
            or (bool(c["missing"]) and any(g["passed"] for g in report.get("gates", {}).values()))):
        raise ValueError("inconsistent_supplement")
    report["audit"] = check
    report["models"] = json.loads((x / "train/models.json").read_bytes())
    report["modelSha"] = training["models"]
    notice = json.loads((x / "next/seal.json").read_bytes())
    waiting = x / "next/waiting.csv.gz"
    if (notice["state"] != "waiting" or notice["models"] != training["models"]
            or notice["snapshotSha"] != digest(waiting) or notice["signal"] <= report["end"]):
        raise ValueError("waiting_changed")
    snapshot = read_ledger(waiting)
    verify(snapshot)
    if len(snapshot) != notice["n"]:
        raise ValueError("snapshot_count")
    report["forward"] = {k: notice[k] for k in ("n", "candidates", "signal", "entry", "exit", "counts", "snapshotSha")}
    fields = ["symbol", "cik", "group", *STRATEGIES, "price", "filed", "accession", "holdingFiled",
              "holdingRef", "settlement", "fixedScore", "yearlyScore", *ADDED]
    ungraded = snapshot[fields].sort_values("symbol").to_json(orient="records", double_precision=12)
    report["periods"] = seal["grid"]
    report["curvesOrder"] = list(CURVES)
    frame = read_ledger(records)
    if len(frame) != c["eligible"] or set(frame.signal) != set(seal["grid"]):
        raise ValueError("missing_records")
    if "all" in report:
        curves(report, frame)
    report["breadth"] = {name: int(frame.loc[frame[name] == "bearish", "cik"].nunique()) for name in STRATEGIES}
    history = read(records)
    sections = cases(history)
    report["pathRisk"], paths = after_entry(x, x.parent/"large/market/SPY.csv", history, STRATEGIES, report["gapDates"])
    roll = {r["symbol"]: [r["cik"], r["name"], r["group"], r["status"], r["coverage"]]
            for r in json.loads(firms.read_bytes())}
    if len(roll) != c["candidates"]:
        raise ValueError("reused_symbol")
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    save(output, "overview", report)
    save(output, "issuers", roll)
    save(output, "paths", paths)
    save(output, "waiting", json.loads(ungraded))
    for year, rows in sorted(sections.items()):
        save(output, "shorts-"+year, rows)
    print("Published", len(roll), "candidates and", sum(map(len, sections.values())), "cases")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("external", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    publish(options.external, options.output)
