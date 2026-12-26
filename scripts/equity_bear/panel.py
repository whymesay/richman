"""Build a locked forecast ledger first. Outcome and cost calculations are in a separate command."""

import argparse
import gzip
import json
from collections import Counter
from datetime import date
from pathlib import Path

import pandas as pd

from backend.company_financials import parse_facts
from backend.equity_composite import Timeline
from backend.equity_downside import unseen
from backend.research_analysis import BENCHMARK_ID
from scripts.equity_oos.panel import (
    AS_OF,
    DAYS,
    FIRST,
    PLAN,
    THROUGH,
    compressed,
    digest,
    inputs,
    member,
    read_prices,
    write_json,
)
from scripts.equity_oos.transfer import check_issuers

from .collect import POOL, companies
from .factors import ASSETS, FACTORS, KEYS, RULE, cover, load_interest, predict, quality, settlement, technical
from .population import bucket, prior
from .short_interest import dates

PROTOCOL = "f617954e9889a33eecd68e59108f8e4ff5411bd77d8be3f5b26afc67a302176c"
GAPS = "14fcc361fb15c7a3dfbafcaeacfaa6a9dc3956c361ab479be2abf3b65722cfca"
PARTITIONS = "eb2231fb99877d6c2a748613d1d81d67f43bc7f963d5daf8b683a2d808e6166d"
GRID = tuple(range(DAYS.index(date(2021, 4, 1)), len(DAYS) - 20, 20))
HISTORY = tuple(i for i in range(FIRST, len(DAYS) - 20, 20)
                if date(2018, 2, 1) <= DAYS[i] and DAYS[i+20] < DAYS[GRID[0]])
OBSERVABLE = ("symbol", "cik", "signal", "group", "original", "price", "filed", "financialDate", "accession",
              "growth", "margin", "multiple", "rank", "trend", "strength", "operations", "valuation")


def forecast(line: Timeline, issuer: dict, annuals: list, interest: dict, i: int) -> tuple[dict | None, str]:
    day = DAYS[i]
    call = line.calls.get(day)
    if not call or call.issue or not call.direction:
        return None, call.issue if call and call.issue else "prices"
    report = line.filings[call.financialDate]
    if not report.filed <= report.available < day or not call.pe or call.pe <= 0:
        raise ValueError("invalid_forecast_date")
    row = {
        "symbol": issuer["symbol"], "cik": issuer["cik"], "signal": str(day), "group": issuer["group"],
        "original": call.direction, "price": call.close, "filed": str(report.filed),
        "financialDate": str(report.available), "accession": report.reference, "growth": report.growthPct,
        "margin": report.marginChangePp, "multiple": call.pe, "rank": call.peRankPct,
        "trend": call.trend, "strength": call.strength, "operations": call.operations, "valuation": call.valuation,
        "yield": 1 / call.pe,
        **quality(annuals, day), **cover(interest[day], issuer.get("aliases", [issuer["symbol"]])),
        **technical(line, i),
    }
    return row, "eligible"


def verify(rows: pd.DataFrame, issuers: list[dict], development: bool) -> None:
    by_id = {x["cik"]: x for x in issuers}
    if (rows.empty or rows.duplicated(["signal", "cik"]).any() or rows[list(OBSERVABLE)].isna().any().any()
            or not ((rows.filed <= rows.financialDate) & (rows.financialDate < rows.signal)).all()):
        raise ValueError("invalid_ledger")
    for field in ("annualFiled", "priorFiled"):
        got = rows[field].notna()
        if not (rows.loc[got, field] < rows.signal[got]).all():
            raise ValueError("annual_report_lookahead")
    if ((pd.to_datetime(rows.signal) - pd.to_datetime(rows.settlement)).dt.days.lt(15).any()
            or (rows.cover.notna() & rows.settlement.isna()).any()):
        raise ValueError("short_interest_lookahead")
    grid = HISTORY if development else (*GRID, len(DAYS)-1)
    days = {str(DAYS[i]) for i in grid}
    for cohort, subset in rows.groupby("group"):
        if set(subset.signal) != days:
            raise ValueError("missing_forecast_date")
    if set(rows.group) != ({"Dev"} if development else {"A", "B"}):
        raise ValueError("missing_cohort")
    for cik, group in rows.groupby("cik"):
        company = by_id[cik]
        if (not group.symbol.eq(company["symbol"]).all()
                or not group.group.eq("Dev" if development else bucket(cik)).all()
                or any(not member(company, day) for day in group.signal)):
            raise ValueError("stock_universe_mismatch")
    for side in ("bullish", "bearish", "neutral"):
        quotas = rows.groupby(KEYS)["original"].apply(lambda x: int(x.eq(side).sum()))
        if not rows.groupby(KEYS)["candidate"].apply(lambda x: int(x.eq(side).sum())).equals(quotas):
            raise ValueError("coverage_changed")


def read_ledger(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype={"cik": str, "symbol": str}, keep_default_na=False, na_values=[""])


def save_table(frame: pd.DataFrame, path: Path):
    with compressed(path) as stream:
        frame.to_csv(stream, index=False, lineterminator="\n")


def check_plan(si: Path) -> None:
    docs = Path(__file__).resolve().parents[2] / "docs"
    if (digest(docs / "equity-bear-protocol.md") != PROTOCOL or digest(docs / "equity-bear-missing.md") != GAPS
            or digest(si / "parts.json") != PARTITIONS):
        raise ValueError("protocol_changed")


def verify_batches(si: Path, rows: pd.DataFrame) -> None:
    schedule = [date.fromisoformat(d) for d in dates(si / "parts.json")]
    for day, sample in rows.groupby("signal"):
        batch = settlement(schedule, date.fromisoformat(day))
        if not batch or not sample.settlement.eq(str(batch)).all():
            raise ValueError("unexpected_short_interest_batch")


def build(large: Path, mid: Path, small: Path, si: Path, output: Path, development: bool) -> None:
    check_plan(si)
    old = prior(large, mid)
    if development:
        root, grid, source = large, HISTORY, "develop"
        pool = [dict(r, group="Dev") for r in json.loads((large / "pool.json").read_bytes()) if not unseen(r["cik"])]
    else:
        root, grid, source = small, (*GRID, len(DAYS)-1), "holdout"
        pool = companies(small)
        check_issuers(old, pool)
    spy_path = large / "market/SPY.csv"
    spy, _, _ = read_prices(spy_path, BENCHMARK_ID)
    if not spy or spy.through != THROUGH:
        raise ValueError("unavailable_spy")
    output.mkdir(exist_ok=False, mode=0o700, parents=True)
    interest = load_interest(si / source, [DAYS[i] for i in grid])
    metadata, ledger = [], []
    for n, issuer in enumerate(pool, start=1):
        info = dict(issuer)
        planned = [i for i in grid if member(issuer, str(DAYS[i]))]
        line, _ = inputs(root, issuer, spy, info)
        annuals = []
        if line:
            path = root / "facts" / f"CIK{issuer['cik']}.json.gz"
            annuals = [r for r in parse_facts(gzip.decompress(path.read_bytes()), issuer["cik"], THROUGH, AS_OF)
                       if r.period == "annual"]
        counts = Counter()
        info["snapshot"] = "outside"
        for i in planned:
            row, reason = forecast(line, issuer, annuals, interest, i) if line else (None, info["status"])
            if DAYS[i] == THROUGH:
                info["snapshot"] = reason
            else:
                counts[reason] += 1
            if row:
                ledger.append(row)
        info["coverage"] = dict(counts)
        metadata.append(info)
        if n % 40 == 0:
            print(f"Processed {n}/{len(pool)} issuers", flush=True)
    data = pd.DataFrame.from_records(ledger).sort_values(ASSETS, ignore_index=True)
    for key in FACTORS:
        data[key] = pd.to_numeric(data[key])
    scored = predict(data)
    frame = pd.concat([data, scored.drop(columns=ASSETS)], axis=1)
    verify(frame, pool, development)
    verify_batches(si, frame)
    for info in metadata:
        if int(((frame.cik == info["cik"]) & (frame.signal != str(THROUGH))).sum()) != info["coverage"].get(
                "eligible", 0):
            raise ValueError("ledger_coverage_inconsistent")
    out = output / "predictions.csv.gz"
    save_table(frame, out)
    verify(read_ledger(out), pool, development)
    write_json(output / "companies.json", metadata)
    periods = sorted({str(pair[0]) for pair in interest.values() if pair[0]})
    package = {"rule": RULE, "development": development, "protocolSha": PROTOCOL, "gapSha": GAPS,
               "ijrSha": digest(small / "market/IJR.csv"), "partitionSha": PARTITIONS,
               "rosterSha": PLAN if development else POOL, "spySha": digest(spy_path),
               "ledgerSha": digest(out), "companiesSha": digest(output / "companies.json"),
               "periods": {d: digest(si / source / f"{d}.json.gz") for d in periods},
               "grid": [str(DAYS[i]) for i in grid], "rows": len(frame)}
    write_json(output / "seal.json", package)
    print("Sealed", len(frame), "predictions", package["ledgerSha"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("large", "mid", "small", "interest", "output"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--development", action="store_true")
    args = cli.parse_args()
    build(args.large, args.mid, args.small, args.interest, args.output, args.development)
