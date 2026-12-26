"""Pre-outcome snapshot of the same three methods. Does not enter the external historical test."""

import argparse
from collections import Counter
from pathlib import Path

import pandas as pd

from backend.research_analysis import BENCHMARK_ID
from scripts.equity_bear.panel import read_ledger, save_table
from scripts.equity_bear.settle import security
from scripts.equity_oos.forward_check import WINDOW
from scripts.equity_oos.panel import DAYS, THROUGH, digest, member, read_prices, write_json

from .collect import POOL, issuers
from .inputs import fund
from .model import ASSETS, KEYS, PLAN, TERMS, check_plan, holdings, score
from .panel import DIRECTIONS_CHECK, OBSERVABLE_COLUMNS, company_rows, load_models

PROTOCOL = "7748652290beb355aeab4770aaf674882e0b2388bef54d852643e843cf2802f3"


def verify(frame: pd.DataFrame):
    if (frame.empty or frame[OBSERVABLE_COLUMNS].isna().any().any() or frame.cik.duplicated().any()
            or frame.symbol.duplicated().any() or not frame.symbol.str.fullmatch("[A-Z]{1,5}").all()
            or not frame.signal.eq(str(THROUGH)).all() or set(frame.group) != {"A", "B"}
            or not ((frame.holdingFiled < frame.signal) & (frame.filed <= frame.financialDate)
                    & (frame.financialDate < frame.signal) & (frame.afterReport <= frame.signal)
                    & (frame.anchorDifferencePct.abs() <= 2.000000001)).all()
            or not frame.earlierBatch.eq("2026-10-30").all() or not frame.settlement.eq("2026-11-30").all()
            or set(frame.columns).intersection({"entry", "exit", "move", "status", "open", "close", "dividendPct"})):
        raise ValueError("invalid_unresolved_panel")
    for _, group in frame.groupby(KEYS):
        if any(Counter(group.original) != Counter(group[k]) for k in DIRECTIONS_CHECK):
            raise ValueError("snapshot_coverage")


def freeze(large: Path, small: Path, x: Path, archive: Path, output: Path):
    check_plan()
    if digest(Path(__file__).resolve().parents[2] / "docs/equity-external-forward.md") != PROTOCOL:
        raise ValueError("forward_plan_changed")
    firms = issuers(x)
    funds = {"SPY": large / "market/SPY.csv", "IJR": small / "market/IJR.csv", "IWM": x / "market/IWM.csv"}
    anchors = {k: security(path)[THROUGH][1] for k, path in funds.items()}
    fits = load_models(archive, x, funds["SPY"], True)
    spy, _, _ = read_prices(funds["SPY"], BENCHMARK_ID)
    holding = fund(x)
    position = holdings(x / "interest/next", (len(DAYS)-1,))
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    rows, inventory = [], []
    for n, company in enumerate(firms):
        if not member(company, str(THROUGH)):
            continue
        info = dict(company)
        current, status = company_rows(x, company, spy, position, holding, info, [len(DAYS)-1])
        if sum(status.values()) != 1 or status.get("eligible", 0) != len(current):
            raise ValueError("incomplete_snapshot_coverage")
        info["coverage"] = status
        inventory.append(info)
        rows.extend(current)
        if n % 100 == 0:
            print("Screened", n, flush=True)
    data = pd.DataFrame(rows).sort_values(ASSETS, ignore_index=True)
    for k in TERMS:
        data[k] = pd.to_numeric(data[k])
    save_table(data, output / "inputs.csv.gz")
    frame = read_ledger(output / "inputs.csv.gz")
    current = frame.join(score(frame, fits).drop(columns=ASSETS))
    verify(current)
    save_table(current, output / "waiting.csv.gz")
    verify(read_ledger(output / "waiting.csv.gz"))
    write_json(output / "companies.json", inventory)
    notice = {
        "state": "waiting", "signal": str(THROUGH), "entry": str(WINDOW[1]), "exit": str(WINDOW[-1]),
        "n": len(current), "candidates": len(inventory), "forwardPlan": PROTOCOL, "testPlan": PLAN, "roster": POOL,
        "anchors": anchors, "position": position[2], "funds": {k: digest(p) for k, p in funds.items()},
        "models": digest(archive / "models.json"), "snapshotSha": digest(output / "waiting.csv.gz"),
        "inputs": digest(output / "inputs.csv.gz"), "companies": digest(output / "companies.json"),
        "counts": {k: dict(Counter(current[k])) for k in ("original", "fixed", "yearly")},
    }
    write_json(output / "seal.json", notice)
    print("Sealed", len(current), "future rows", notice["snapshotSha"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("large", "small", "external", "archive", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    freeze(args.large, args.small, args.external, args.archive, args.output)
