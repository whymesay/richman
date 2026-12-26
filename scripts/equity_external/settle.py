"""Join the separately sealed IWM proxy forecasts with 20-session returns once."""

import argparse
import json
from collections import Counter
from math import isclose
from pathlib import Path

import pandas as pd

from scripts.equity_bear.panel import read_ledger, save_table
from scripts.equity_bear.settle import bounds, returns, security
from scripts.equity_oos.panel import DAYS, digest, write_json

from .collect import MATCHES, POOL, issuers
from .inputs import market
from .metrics import BENCHMARKS, MODELS, quotas, statistics
from .model import ASSETS, GRID, PLAN, RULE, YEARS, D, check_plan
from .panel import check, load_models


def forecasts(external: Path, archive: Path, folder: Path, funds: dict):
    check_plan()
    pool = issuers(external)
    seal = json.loads((folder / "seal.json").read_bytes())
    expected = {
        "rule": RULE, "protocol": PLAN, "modelSha": digest(archive / "seal.json"), "roster": POOL,
        "matches": MATCHES, "funds": digest(external / "pool/filings.json"),
        "ledger": digest(folder / "predictions.csv.gz"), "inputs": digest(folder / "inputs.csv.gz"),
        "companies": digest(folder / "companies.json"), "grid": [str(DAYS[i]) for i in GRID],
        **{key: digest(path) for key, path in funds.items()},
    }
    if any(seal[k] != v for k, v in expected.items()):
        raise ValueError("changed_external_seal")
    for d, expected in seal["positions"].items():
        if digest(external / "interest/test" / (d+".json.gz")) != expected:
            raise ValueError("changed_short_interest")
    models = load_models(archive, external, funds["spy"], True)
    frame = read_ledger(folder / "predictions.csv.gz")
    check(frame, pool, models)
    inventory = json.loads((folder / "companies.json").read_bytes())
    if len(frame) != seal["count"] or len(inventory) != len(pool):
        raise ValueError("changed_universe")
    for item, original in zip(inventory, pool, strict=True):
        if not all(item[k] == v for k, v in original.items()):
            raise ValueError("issuer_changed")
        for key, file in (("priceSha", "market/" + item["symbol"] + ".csv"),
                          ("metaSha", "market/" + item["symbol"] + ".meta"),
                          ("factsSha", "facts/CIK" + item["cik"] + ".json.gz")):
            if key in item and digest(external / file) != item[key]:
                raise ValueError("source_changed")
    return frame, inventory, seal


def price(frame, external, funds, grid=GRID):
    windows = {str(DAYS[i]): DAYS[i+1:i+21] for i in grid}
    if set(windows) != set(frame.signal):
        raise ValueError("wrong_evaluation_days")
    benchmark = {}
    for signal, days in windows.items():
        if len(days) != 20:
            raise ValueError("wrong_holding_period")
        point = {"entry": str(days[0]), "exit": str(days[-1])}
        for key, series in funds.items():
            result = returns(series, days)
            if not result:
                raise ValueError("missing_benchmark")
            point[key+"Move"], point[key+"DividendPct"] = result[2:]
        benchmark[signal] = point
    labels = []
    for symbol, records in frame.groupby("symbol"):
        tape = market(external / "market" / (symbol + ".csv")).prices
        for row in records.itertuples():
            anchor = tape.get(D(row.signal))
            if not anchor or not isclose(row.price, anchor[1], rel_tol=1e-10):
                raise ValueError("price_changed")
            window = windows[row.signal]
            realized = returns(tape, window)
            holes = [str(d) for d in window if d not in tape]
            current = dict(signal=row.signal, group=row.group, cik=row.cik, **benchmark[row.signal],
                           horizon=20, status="missing" if holes else "complete", missingDays=" ".join(holes))
            for k, val in zip(("open", "close", "move", "dividendPct"), realized or (None,)*4, strict=True):
                current[k] = val
            labels.append(current)
    result = frame.merge(pd.DataFrame(labels), on=ASSETS, how="left", validate="one_to_one")
    if len(result) != len(frame) or result.status.isna().any():
        raise ValueError("outcomes_missing")
    return result


def evaluate(large: Path, small: Path, external: Path, archive: Path, folder: Path, output: Path):
    paths = {"spy": large / "market/SPY.csv", "ijr": small / "market/IJR.csv", "iwm": external / "market/IWM.csv"}
    forecasts_only, inventory, seal = forecasts(external, archive, folder, paths)
    funds = {k: security(file) for k, file in paths.items()}
    frame = price(forecasts_only, external, funds)
    gaps = frame[frame.status.ne("complete")]
    skipped = sorted(set(gaps.signal))
    complete = frame[~frame.signal.isin(skipped)]
    reasons = Counter()
    for x in inventory:
        reasons.update(x["coverage"])
    if reasons["eligible"] != len(frame):
        raise ValueError("unmatched_eligible")
    output.mkdir(mode=0o700, exist_ok=False, parents=True)
    save_table(frame, output / "outcomes.csv.gz")
    pairs = quotas(frame)
    matched = all(r["original"] == r["fixed"] == r["yearly"] for r in pairs)
    observed = {
        "candidates": len(inventory), "statuses": dict(Counter(c["status"] for c in inventory)),
        "planned": sum(reasons.values()), "reasons": dict(reasons), "eligible": len(frame),
        "issuers": int(frame.cik.nunique()), "missing": len(gaps), "completeDates": int(complete.signal.nunique()),
        "matched": matched, "quotas": pairs, "interest": dict(Counter(frame.interestStatus)),
    }
    limits = {}
    for name in MODELS:
        values = bounds(frame.assign(candidate=frame[name]))
        limits["original"], limits[name] = values["original"], values["candidate"]
    financial = DAYS[GRID[0]+1:GRID[-1]+21]
    result = {
        "rule": RULE, "cover": observed, "start": str(financial[0]), "end": str(financial[-1]), "allDays": len(GRID),
        "bounds": limits, "gapDates": skipped, "protocolSha": PLAN, "ledgerSha": seal["ledger"],
        "outcomeSha": digest(output / "outcomes.csv.gz"), "diagnosticOnly": bool(skipped),
        "missing": gaps[["signal", "symbol", "group", "original", "fixed", "yearly", "missingDays"]].to_dict("records"),
        "promoted": False,
    }
    if observed["completeDates"] >= 12 and set(complete.signal.str[:4]) == {str(y) for y in YEARS}:
        holds = {key: sum(returns(funds[key], financial)[2:]) for key in BENCHMARKS}
        totals, days = statistics(complete, holds, observed)
        result.update(totals)
        days.to_csv(output / "daily.csv", lineterminator="\n")
    write_json(output / "report.json", result)
    print("Verified", len(frame), "outcomes", len(gaps), "unpriced", observed["completeDates"], "complete dates")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("large", "small", "external", "archive", "folder", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    evaluate(args.large, args.small, args.external, args.archive, args.folder, args.output)
