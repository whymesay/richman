"""Build separate, inspectable training and blinded external forecast ledgers."""

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from backend.equity_downside import unseen
from backend.research_analysis import BENCHMARK_ID
from scripts.equity_bear.panel import OBSERVABLE, read_ledger, save_table
from scripts.equity_bear.population import bucket
from scripts.equity_bear.settle import returns
from scripts.equity_oos.metrics import DIRECTIONS
from scripts.equity_oos.panel import DAYS, PLAN, digest, inputs, member, read_prices, write_json

from .collect import MATCHES, POOL, issuers
from .inputs import filings, fund, histories, identity, market
from .model import ADDED, ASSETS, GRID, KEYS, RULE, TERMS, TRAIN, check_plan, features, holdings, score, train
from .model import PLAN as PROTOCOL

STRATEGIES = ("original", "fixed", "yearly")
DIRECTIONS_CHECK = [*STRATEGIES, *(k + "Removed" for k in ADDED)]


def training(large: Path, external: Path, output: Path):
    check_plan()
    if digest(large / "pool.json") != PLAN:
        raise ValueError("wrong_development_cohort")
    population = [r for r in json.loads((large / "pool.json").read_bytes()) if not unseen(r["cik"])]
    forbidden = {i["cik"] for i in issuers(external)}
    if len(population) != 468 or forbidden.intersection(r["cik"] for r in population):
        raise ValueError("wrong_development_issuers")
    output.mkdir(mode=0o700, exist_ok=False, parents=True)
    proxy = large / "market/SPY.csv"
    spy, _, _ = read_prices(proxy, BENCHMARK_ID)
    positions = holdings(external / "interest/train", TRAIN)
    rows, inventory = [], []
    for n, company in enumerate(population, 1):
        facts = dict(company, group="Dev")
        line, cash = inputs(large, company, spy, facts)
        inventory.append(facts)
        if not line:
            continue
        path = large / "facts" / ("CIK" + company["cik"] + ".json.gz")
        annuals = [r for r in filings(path, company["cik"]) if r.period == "annual"]
        tape = {d: (bar.open, bar.close, cash[d]) for d, bar in line.stock.items()}
        for i in TRAIN:
            if not member(company, str(DAYS[i])):
                continue
            row, _ = features(line, facts, annuals, positions, i)
            if not row:
                continue
            span = DAYS[i+1:i+21]
            values = returns(tape, span)
            rows.append(dict(row, entry=str(span[0]), exit=str(span[-1]), move=values[2] if values else None))
        if n % 50 == 0:
            print("Prior issuers", n, flush=True)
    frame = pd.DataFrame(rows).sort_values(ASSETS, ignore_index=True)
    if (frame[OBSERVABLE_COLUMNS].isna().any().any() or set(frame.signal) != {str(DAYS[i]) for i in TRAIN}
            or not (frame.financialDate < frame.signal).all() or (frame.afterReport > frame.signal).any()):
        raise ValueError("invalid_training_data")
    write_json(output / "companies.json", inventory)
    save_table(frame, output / "train.csv.gz")
    fitted = train(read_ledger(output / "train.csv.gz"), forbidden)
    write_json(output / "models.json", fitted)
    write_json(output / "seal.json", {
        "models": digest(output / "models.json"), "rows": digest(output / "train.csv.gz"),
        "companies": digest(output / "companies.json"), "positions": positions[2], "spy": digest(proxy),
        "rule": RULE, "protocol": PROTOCOL, "prior": PLAN, "excluded": POOL,
    })
    print(len(frame), "prior rows;", len(fitted), "annual models", digest(output / "models.json"))


OBSERVABLE_COLUMNS = list(OBSERVABLE)


def load_models(archive: Path, external: Path, spy: Path, full_check: bool = False):
    seal = json.loads((archive / "seal.json").read_bytes())
    if (seal["models"] != digest(archive / "models.json") or seal["rows"] != digest(archive / "train.csv.gz")
            or seal["companies"] != digest(archive / "companies.json") or seal["spy"] != digest(spy)
            or seal["rule"] != RULE or seal["protocol"] != PROTOCOL or seal["prior"] != PLAN or seal["excluded"] != POOL):
        raise ValueError("changed_model_ledger")
    fits = json.loads((archive / "models.json").read_bytes())
    if full_check:
        forbidden = {r["cik"] for r in issuers(external)}
        if fits != train(read_ledger(archive / "train.csv.gz"), forbidden):
            raise ValueError("annual_fit_changed")
    return fits


def company_rows(external: Path, company: dict, spy, positions, held: dict, info: dict, planned: list[int]):
    path = external / "market" / (company["symbol"] + ".csv")
    statements = external / "facts" / ("CIK" + company["cik"] + ".json.gz")
    if not path.exists():
        info["status"] = "missingPrice"
        return [], {"missingPrice": len(planned)}
    info.update(priceSha=digest(path), metaSha=digest(path.with_suffix(".meta")))
    if not statements.exists():
        info["status"] = "missingFacts"
        return [], {"missingFacts": len(planned)}
    info["factsSha"] = digest(statements)
    quotes = market(path)
    info.update(invalid=quotes.invalid, breaks=[str(d) for d in quotes.breaks])
    observations = filings(statements, company["cik"])
    if not observations:
        info["status"] = "noFilings"
        return [], {"noFilings": len(planned)}
    annuals = [r for r in observations if r.period == "annual"]
    lines = histories(quotes, company["symbol"], spy, observations)
    info["status"] = "available"
    rows, reasons = [], Counter()
    for i in planned:
        day = DAYS[i]
        anchor, error = identity(company, day, held, quotes)
        if not anchor:
            reasons[error] += 1
            continue
        if day not in lines:
            reasons["shortTape" if day in quotes.prices else "prices"] += 1
            continue
        line, divisor = lines[day]
        row, status = features(line, company, annuals, positions, i)
        reasons[status] += 1
        if row:
            row.update(anchor, price=quotes.prices[day][1], segmentDivisor=divisor)
            rows.append(row)
    return rows, dict(reasons)


def check(frame: pd.DataFrame, pool: list[dict], fits: dict):
    if (frame.empty or set(frame.group) != {"A", "B"} or frame.duplicated(["cik", "signal"]).any()
            or frame[OBSERVABLE_COLUMNS].isna().any().any()
            or set(frame.columns).intersection({"open", "move", "close", "spyMove", "exit", "dividendPct", "entry"})
            or not ((frame.holdingEnd <= frame.holdingFiled) & (frame.holdingFiled < frame.signal)
                    & (frame.filed <= frame.financialDate) & (frame.financialDate < frame.signal)
                    & (frame.afterReport <= frame.signal) & (frame.anchorDifferencePct.abs() <= 2.000000001)).all()):
        raise ValueError("invalid_external_prediction")
    for field in ("annualFiled", "priorFiled"):
        known = frame[field].notna()
        if (frame.loc[known, field] >= frame.signal[known]).any():
            raise ValueError("future_annual")
    age = (pd.to_datetime(frame.signal) - pd.to_datetime(frame.settlement)).dt.days
    if not age.between(15, 40).all() or not (frame.earlierBatch < frame.settlement).all():
        raise ValueError("invalid_position_lag")
    for _, group in frame.groupby("group"):
        if set(group.signal) != {str(DAYS[i]) for i in GRID}:
            raise ValueError("missing_signal_dates")
    index = {item["cik"]: item for item in pool}
    for cik, group in frame.groupby("cik"):
        item = index[cik]
        if (not group.symbol.eq(item["symbol"]).all() or not group.group.eq(bucket(cik)).all()
                or not all(member(item, day) for day in group.signal)):
            raise ValueError("issuers_changed")
    for _, sample in frame.groupby(KEYS):
        counts = Counter(sample.original)
        if set(counts) - set(DIRECTIONS) or any(Counter(sample[k]) != counts for k in DIRECTIONS_CHECK):
            raise ValueError("lost_external_coverage")
    expected = score(frame, fits)
    for key in expected:
        if expected[key].dtype.kind == "f":
            if not np.allclose(frame[key], expected[key], atol=1e-10, rtol=0):
                raise ValueError("factor_calculation_mismatch")
        elif not expected[key].equals(frame[key]):
            raise ValueError("ranking_changed")


def panel(large: Path, small: Path, external: Path, archive: Path, output: Path):
    check_plan()
    pool = issuers(external)
    proxy = large / "market/SPY.csv"
    models = load_models(archive, external, proxy, True)
    spy, _, _ = read_prices(proxy, BENCHMARK_ID)
    held = fund(external)
    positions = holdings(external / "interest/test", GRID)
    output.mkdir(mode=0o700, exist_ok=False, parents=True)
    rows, inventory = [], []
    for n, issuer in enumerate(pool, 1):
        info = dict(issuer)
        planned = [i for i in GRID if member(issuer, str(DAYS[i]))]
        if planned:
            active, reasons = company_rows(external, issuer, spy, positions, held, info, planned)
        else:
            info["status"], active, reasons = "outside", [], {}
        if sum(reasons.values()) != len(planned) or reasons.get("eligible", 0) != len(active):
            raise ValueError("membership_accounting")
        info["coverage"] = reasons
        inventory.append(info)
        rows.extend(active)
        if n % 50 == 0:
            print("Scored", n, "issuers", flush=True)
    frame = pd.DataFrame(rows).sort_values(ASSETS, ignore_index=True)
    for k in TERMS:
        frame[k] = pd.to_numeric(frame[k])
    # Score the same parsed numbers that will be available to a later auditor.
    save_table(frame, output / "inputs.csv.gz")
    frame = read_ledger(output / "inputs.csv.gz")
    scored = frame.join(score(frame, models).drop(columns=ASSETS))
    check(scored, pool, models)
    save_table(scored, output / "predictions.csv.gz")
    check(read_ledger(output / "predictions.csv.gz"), pool, models)
    write_json(output / "companies.json", inventory)
    write_json(output / "seal.json", {
        "rule": RULE, "protocol": PROTOCOL, "modelSha": digest(archive / "seal.json"), "roster": POOL,
        "matches": MATCHES, "funds": digest(external / "pool/filings.json"), "positions": positions[2],
        "spy": digest(proxy), "ijr": digest(small / "market/IJR.csv"), "iwm": digest(external / "market/IWM.csv"),
        "ledger": digest(output / "predictions.csv.gz"), "inputs": digest(output / "inputs.csv.gz"),
        "companies": digest(output / "companies.json"), "grid": [str(DAYS[i]) for i in GRID], "count": len(scored),
    })
    print("Sealed", len(scored), "issuer dates", digest(output / "predictions.csv.gz"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    for name, keys in (("train", ["large", "external", "archive"]),
                       ("predict", ["large", "small", "external", "archive", "output"])):
        parser = sub.add_parser(name)
        for key in keys:
            parser.add_argument(key, type=Path)
    args = cli.parse_args()
    if args.action == "train":
        training(args.large, args.external, args.archive)
    else:
        panel(args.large, args.small, args.external, args.archive, args.output)
