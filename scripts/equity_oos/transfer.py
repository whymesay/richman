"""Issuer-disjoint replication in the S&P 400 after closing the main experiment.

No training or parameter selection. Holding the original long and short counts
fixed within each day is a ranking diagnostic, not a new deployable signal.
"""

import argparse
import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

import pandas as pd

from backend.company_financials import CATALOG_CIKS
from backend.equity_downside import FACTORS, FrozenModel
from backend.equity_experiment import MODEL_SHA
from backend.research_analysis import BENCHMARK_ID

from .evaluate import check_inputs, read_panel
from .metrics import bootstrap, compare, daily, portfolio
from .panel import (
    CUTOFF,
    DAYS,
    FIRST,
    OUTCOMES,
    PLAN,
    SIGNALS,
    THROUGH,
    as_of,
    compressed,
    digest,
    inputs,
    member,
    outcome,
    read_prices,
    write_json,
)

SECOND = "ff134ce579baa401a8bb628db62bb4548bb439eca2364a018904022cac435612"
GRID = [i for i in range(FIRST, len(DAYS) - 20, 20) if i >= CUTOFF]
SIGNAL_DATES = frozenset(str(DAYS[i]) for i in GRID)


def roster_hash(issuers: list[dict]) -> str:
    """Recover either original roster from its expanded coverage inventory."""
    roster = [{k: r[k] for k in ("symbol", "cik", "name", "sector", "membership")} for r in issuers]
    return sha256(json.dumps(roster, indent=1).encode()).hexdigest()


def check_issuers(primary: list[dict], group: list[dict]) -> None:
    forbidden = {r["cik"] for r in primary} | set(CATALOG_CIKS.values())
    tickers = {r["symbol"] for r in primary} | {k.split(":")[1] for k in CATALOG_CIKS}
    for r in group:
        if not re.fullmatch("[0-9]{10}", r["cik"]) or not re.fullmatch("[A-Z][A-Z.]{0,9}", r["symbol"]):
            raise ValueError("transfer_invalid_issuer")
        if r["cik"] in forbidden or r["symbol"] in tickers:
            raise ValueError("transfer_issuer_overlap")
        forbidden.add(r["cik"])
        tickers.add(r["symbol"])


def check_population(frame: pd.DataFrame, issuers: list[dict]) -> None:
    """Include companies without outcomes when checking the information set for ranking."""
    registered = {r["cik"]: r for r in issuers}
    seen = Counter()
    if not ((frame.filed <= frame.financialDate) & (frame.financialDate < frame.signal)).all():
        raise ValueError("disclosure_lookahead")
    for row in frame[["cik", "symbol", "signal"]].itertuples(index=False):
        issuer = registered.get(row.cik)
        if (not issuer or row.symbol != issuer["symbol"] or row.signal not in SIGNAL_DATES
                or not member(issuer, row.signal)):
            raise ValueError("transfer_ineligible_stock")
        seen[row.cik] += 1
    for cik, issuer in registered.items():
        windows = issuer["windows"]
        if seen[cik] != windows.get("eligible", 0) + windows.get("outcomeGap", 0):
            raise ValueError("transfer_missing_stock")


def rank_sides(known: pd.DataFrame) -> pd.Series:
    """Decide before inspecting any returns, missing prices, or future membership changes."""
    data = known[["signal", "original", "cik", "score"]]
    if (data.empty or not data.index.is_unique or data.duplicated(["signal", "cik"]).any()
            or not data.score.between(0, 1).all()
            or not data.original.isin(["bullish", "bearish", "neutral"]).all()):
        raise ValueError("invalid_rank_panel")
    ordered = data.sort_values(["signal", "score", "cik"], ascending=[True, False, True])
    day = ordered.groupby("signal", sort=False)
    n_short = day.original.transform(lambda x: int((x == "bearish").sum()))
    n_long = day.original.transform(lambda x: int((x == "bullish").sum()))
    choices = pd.Series("neutral", index=ordered.index)
    choices[day.cumcount() < n_short] = "bearish"
    choices[day.cumcount(ascending=False) < n_long] = "bullish"
    return choices.reindex(known.index)


def extract(root: Path, panel: Path, output: Path) -> None:
    """An ex-ante population is written even if the exit prices are unavailable."""
    if digest(root / "pool.json") != SECOND:
        raise ValueError("transfer_roster_changed")
    cohort = json.loads((root / "pool.json").read_text())
    main = json.loads((panel / "inputs.json").read_text())
    if (main["plan"] != PLAN or roster_hash(main["companies"]) != PLAN
            or digest(root / "market/SPY.csv") != main["spySha"]):
        raise ValueError("transfer_benchmark_changed")
    check_issuers(main["companies"], cohort)
    spy, spy_cash, invalid = read_prices(root / "market/SPY.csv", BENCHMARK_ID)
    if invalid or tuple(b.sessionDate for b in spy.bars) != DAYS:
        raise ValueError("transfer_benchmark_missing")
    rows, inventory, total = [], [], Counter()
    for n, r in enumerate(cohort):
        info = dict(r)
        line, cash = inputs(root, r, spy, info)
        reasons = Counter()
        for i in GRID:
            if not member(r, str(DAYS[i])):
                continue
            data, status = as_of(line, i, r) if line else (None, info["status"])
            if data:
                held = outcome(line, i, 20, cash, spy_cash)
                if not held:
                    status = "outcomeGap"
                rows.append(data + (held or [None] * len(OUTCOMES)))
            reasons[status] += 1
        info["windows"] = dict(reasons)
        inventory.append(info)
        total.update(reasons)
        if not (n + 1) % 50:
            print(f"assembled {n + 1}/{len(cohort)}", flush=True)
    output.mkdir(exist_ok=False, parents=True, mode=0o700)
    with compressed(output / "external.csv.gz") as text:
        pd.DataFrame(rows, columns=SIGNALS + OUTCOMES).to_csv(text, index=False)
    write_json(output / "inputs.json", {
        "roster": SECOND, "through": str(THROUGH), "main": PLAN, "windows": dict(total),
        "dataSha": digest(output / "external.csv.gz"), "issuers": inventory,
        "statuses": dict(Counter(c["status"] for c in inventory)), "spySha": digest(panel / "spy.csv"),
    })


def _assess(df: pd.DataFrame, candidate: str, spy: pd.DataFrame) -> dict:
    trial = df.assign(candidate=df[candidate])
    days = daily(trial, [str(DAYS[i]) for i in GRID])
    stats = compare(trial)
    periods = []
    for year, chunk in trial.groupby(trial.signal.str[:4]):
        comparison = compare(chunk)
        original, new = comparison["original"], comparison["candidate"]
        periods.append({
            "year": int(year), "original": original, "candidate": new, "eligible": len(chunk),
            "ahead": (original["bear"] > 0 and new["bear"] > 0
                      and new["bearPrecisionPct"] > original["bearPrecisionPct"]),
        })
    return {
        "full": stats, "years": periods, "portfolio": portfolio(trial, days, spy),
        "intervals": bootstrap(days),
    }


def judge(panel: Path, frozen: Path, sample: Path, destination: Path) -> None:
    metadata = json.loads((sample / "inputs.json").read_text())
    data = sample / "external.csv.gz"
    model_path = frozen / "model.json"
    primary = json.loads((panel / "inputs.json").read_text())["companies"]
    if (digest(model_path) != MODEL_SHA or metadata["roster"] != SECOND or digest(data) != metadata["dataSha"]
            or roster_hash(metadata["issuers"]) != SECOND or roster_hash(primary) != PLAN
            or digest(panel / "spy.csv") != metadata["spySha"] or metadata["main"] != PLAN):
        raise ValueError("transfer_input_changed")
    check_issuers(primary, metadata["issuers"])
    model = FrozenModel.model_validate_json(model_path.read_bytes())
    population = read_panel(data)
    check_population(population, metadata["issuers"])
    forecasts = [model.predict(x) for x in population[list(FACTORS)].itertuples(index=False, name=None)]
    population["score"] = [r[0] for r in forecasts]
    population["fixed"] = [r[1] for r in forecasts]
    population["ranked"] = rank_sides(population)
    # The admission filter below MUST run after ranks and quotas have been fixed.
    has_price = population.exit != ""
    labeled = population[has_price].copy()
    for name in ("horizon", "open", "close", "move", "dividendPct", "spyMove", "spyDividendPct"):
        labeled[name] = pd.to_numeric(labeled[name])
    labeled["horizon"] = labeled.horizon.astype(int)
    check_inputs(labeled, test=True)
    if (not labeled.horizon.eq(20).all() or len(labeled) != metadata["windows"]["eligible"]
            or int((~has_price).sum()) != metadata["windows"].get("outcomeGap", 0)):
        raise ValueError("transfer_coverage_mismatch")
    spy = pd.read_csv(panel / "spy.csv", index_col="date")
    fixed, ranked = (_assess(labeled, key, spy) for key in ("fixed", "ranked"))
    comparison = ranked["full"]["candidate"]
    passed = {
        "coverage": comparison["bear"] >= 200 and comparison["bearDays"] >= 30,
        "years": sum(r["ahead"] for r in ranked["years"]) >= 4,
        "precision": (ranked["intervals"]["bearVsHalf"]["low"] or 0) > 0,
        "improvement": (ranked["intervals"]["bearVsOld"]["low"] or 0) > 0,
    }
    report = {
        "modelSha": MODEL_SHA, "sampleSha": metadata["dataSha"], "pool": len(metadata["issuers"]),
        "statuses": metadata["statuses"], "windows": metadata["windows"], "through": str(THROUGH),
        "former": sum(bool(c["windows"].get("eligible")) and all(p[1] for p in c["membership"])
                      for c in metadata["issuers"]),
        "fixed": fixed, "ranked": ranked, "gates": passed, "passed": all(passed.values()),
    }
    destination.mkdir(exist_ok=False, parents=True, mode=0o700)
    write_json(destination / "transfer.json", report)
    with compressed(destination / "predictions.csv.gz") as file:
        population.to_csv(file, index=False)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path, help="Raw midcap inputs or a saved external panel")
    cli.add_argument("panel", type=Path, help="Original sealed development/test panel directory")
    cli.add_argument("frozen", type=Path, help="Original frozen model directory")
    cli.add_argument("output", type=Path, help="New directory for the external results")
    cli.add_argument("--extract", type=Path, help="If given, make a new external panel here first")
    args = cli.parse_args()
    if args.output.exists() or (args.extract and args.extract.exists()):
        cli.error("Use new directories")
    if args.extract:
        extract(args.root, args.panel, args.extract)
    judge(args.panel, args.frozen, args.extract or args.root, args.output)


if __name__ == "__main__":
    main()
