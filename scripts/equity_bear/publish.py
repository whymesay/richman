"""Create versioned browser assets from the sealed study, without private calendars or user holdings."""

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import pandas as pd

from backend.equity_history import sessions
from scripts.equity_oos.panel import THROUGH, digest

from .events import describe, timing
from .factors import BLOCKS, FACTORS, RULE
from .panel import PROTOCOL, read_ledger
from .path_risk import after_entry
from .statistics import BOOKS, book_days, cumulate

VOTES = ("trend", "strength", "operations", "valuation")
OUTCOMES = ("move", "spyMove", "ijrMove", "dividendPct", "open", "close")


def read(path: Path):
    with gzip.open(path, "rt", newline="") as f:
        return list(csv.DictReader(f))


def save(folder: Path, key: str, body):
    with (folder / f"{key}.json").open("x", encoding="utf-8") as f:
        f.write(json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        f.write("\n")


def convert(row, place: int, count: int) -> list:
    def number(field, digits=6):
        return round(float(row[field]), digits) if row.get(field) else None

    net = borrow = gap = from_close = None
    if row.get("move"):
        borrow = 3 * (date.fromisoformat(row["exit"]) - date.fromisoformat(row["entry"])).days / 365
        net = -float(row["move"]) - float(row["dividendPct"]) - .20 - borrow
        if row.get("open") and row.get("close"):
            gap = 100 * (float(row["open"])/float(row["price"])-1)
            from_close = 100 * (float(row["close"])/float(row["price"])-1)
    return [
        row["symbol"], row["signal"], row["original"], row["candidate"], number("score", 12), place, count,
        row["filed"], row["accession"].split()[-1], row["annualFiled"] or None,
        row["annualRef"].split()[-1] if row["annualRef"] else None,
        [row[k] for k in VOTES], number("price"), number("growth"), number("multiple"), number("rank"),
        row["settlement"], row["interestStatus"], row["borrowSymbol"] or None,
        number("positionCount"), number("dailyVolume"), [number(k, 9) for k in FACTORS],
        [number(k+"Contribution", 9) for k in BLOCKS],
        row.get("entry"), row.get("exit"), *[number(k, 10) for k in OUTCOMES],
        round(net, 10) if net is not None else None, round(borrow, 9) if borrow is not None else None,
        round(gap, 10) if gap is not None else None, round(from_close, 10) if from_close is not None else None,
    ]


def decisions(rows: list) -> list:
    by_group = defaultdict(list)
    for r in rows:
        by_group[r["signal"], r["group"]].append(r)
    cases = []
    for _, section in sorted(by_group.items()):
        ordered = sorted(section, key=lambda r: (-float(r["score"]), r["cik"]))
        for i, r in enumerate(ordered, 1):
            if "status" not in r or r["status"] == "missing" or "bearish" in (r["original"], r["candidate"]):
                cases.append(convert(r, i, len(section)))
    return cases


def contributions(frame: pd.DataFrame) -> dict:
    """Additive average P&L on identical date-level capital, separate from compounded returns."""
    daily = book_days(frame)
    total = frame.move + frame.dividendPct
    duration = (pd.to_datetime(frame.exit) - pd.to_datetime(frame.entry)).dt.days
    parts = {}
    for name in ("original", "candidate"):
        cost = daily[name+"N"].clip(lower=1)
        part = {}
        for side, gain in (("bullish", total - .2), ("bearish", -total - .2 - duration*3/365)):
            active = frame[name].eq(side)
            by_day = gain.where(active, 0.).groupby(frame.signal).sum()/cost
            part[side] = float(by_day.mean())
        part["mean"] = float(daily[name].mean())
        if abs(part["mean"] - part["bullish"] - part["bearish"]) > 1e-9:
            raise ValueError("unbalanced_net_return")
        parts[name] = part
    return parts


def publish(root: Path, output: Path):
    result = root / "results"
    report = json.loads((result / "report.json").read_bytes())
    seal = json.loads((root / "ledger/seal.json").read_bytes())
    prior = json.loads((root / "old-cases.json").read_bytes())
    development = json.loads((root / "dev-report/report.json").read_bytes())
    audit = json.loads((root / "audit.json").read_bytes())
    companies = root / "ledger/companies.json"
    if (report["rule"] != RULE or report["development"] or not development["development"]
            or report["protocolSha"] != PROTOCOL or not report["cover"]["matched"]
            or report["through"] != str(THROUGH) or not audit["matched"]
            or report["ledgerSha"] != seal["ledgerSha"] or seal["companiesSha"] != digest(companies)
            or seal["ledgerSha"] != digest(root / "ledger/predictions.csv.gz")
            or report["outcomeSha"] != digest(result / "outcomes.csv.gz")
            or report["snapshotSha"] != digest(result / "waiting.csv.gz")):
        raise ValueError("unexpected_archived_result")
    rows = read(result / "outcomes.csv.gz")
    snapshot = read(result / "waiting.csv.gz")
    if (len(rows) != audit["settlements"] or len(snapshot) != audit["awaiting"]
            or audit["completeDates"] != report["allDays"] - len(report["gapDates"])
            or any(x["signal"] != str(THROUGH) or "move" in x for x in snapshot)):
        raise ValueError("invalid_publication_dates")
    out = decisions(rows)
    forward = decisions(snapshot)
    days = [str(d) for d in sessions(THROUGH.year+1) if d > THROUGH][:20]
    report["forward"] = {"entry": days[0], "exit": days[-1], **{k: dict(Counter(r[k] for r in snapshot))
                                                           for k in ("original", "candidate")}}
    report["audit"] = audit
    report["events"] = describe(root / "small/market", rows)
    report["timing"] = timing([row for row in rows if row["signal"] not in report["gapDates"]])
    report["pilot"] = {k: development[k] for k in ("allDays", "gapDates", "bounds")}
    report["legacy"] = prior
    report["factors"] = list(FACTORS)
    report["blocks"] = list(BLOCKS)
    report["curves"] = {}
    report["drawdowns"] = {}
    if "overall" in report:
        with (result / "daily.csv").open(newline="") as f:
            rates = {r["signal"]: r for r in csv.DictReader(f)}
        if len(rates) != audit["completeDates"]:
            raise ValueError("missing_curve")
        ends = {r["signal"]: r["exit"] for r in rows}
        frame = read_ledger(result / "outcomes.csv.gz")
        complete = frame[frame.signal.isin(rates)]
        report["contributions"] = contributions(complete)
        for scenario, fee, borrow in (("base", .2, 3), ("zero", 0, 0), ("stress", .4, 6)):
            by_date = book_days(complete, fee, borrow)
            report["drawdowns"][scenario] = {k: cumulate(by_date[k])["drawdownPct"] for k in BOOKS}
            curve = []
            capital = dict.fromkeys(["candidate", "original", "candidateLong", "spy", "ijr"], 1.)
            for day in sorted(ends):
                if day not in report["gapDates"]:
                    for k in capital:
                        capital[k] *= 1 + float(by_date.loc[day, k]) / 100
                curve.append([ends[day], *[round((v-1)*100, 6) for v in capital.values()]])
            report["curves"][scenario] = curve
            total = report["overall"]["costs"][scenario]
            if any(abs(total[k] - (v-1)*100) > 1e-7 for k, v in capital.items()):
                raise ValueError("wrong_end_wealth")
    directory = [
        {**{k: x[k] for k in ("symbol", "name", "cik", "group", "status", "snapshot")},
         "count": x["coverage"].get("eligible", 0), "former": all(b for _, b in x["membership"])}
        for x in json.loads(companies.read_bytes())
    ]
    output.mkdir(exist_ok=False, parents=True)
    report["pathRisk"], paths = after_entry(root/"small", root/"large/market/SPY.csv", rows,
                                            ("original", "candidate"), report["gapDates"])
    save(output, "paths", paths)
    save(output, "summary", report)
    save(output, "directory", directory)
    save(output, "snapshot", forward)
    for year in sorted({r[1][:4] for r in out}):
        save(output, "shorts-"+year, [r for r in out if r[1].startswith(year)])
    print("Published", len(directory), "companies,", len(out), "historical cases,", len(forward), "unresolved.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    publish(args.root, args.output)
