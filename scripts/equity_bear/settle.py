"""Join completed outcomes to an already sealed ledger. No filtering or replacement of unpriced forecasts."""

import argparse
import gzip
import json
from collections import Counter
from datetime import date
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.equity_oos.metrics import BORROW_PCT, ROUND_TRIP_PCT, compare
from scripts.equity_oos.panel import DAYS, PLAN, THROUGH, digest, read_prices, write_json

from .collect import POOL
from .diagnosis import shorts
from .factors import ASSETS, BLOCKS, KEYS, RULE, predict
from .panel import (
    GAPS,
    GRID,
    HISTORY,
    PARTITIONS,
    PROTOCOL,
    check_plan,
    read_ledger,
    save_table,
    verify,
    verify_batches,
)
from .statistics import BOOKS, book_days, cumulate, evidence, gates, paired, short_years


def unseal(folder: Path, market: Path, si: Path, spy: Path, ijr: Path, development: bool):
    check_plan(si)
    seal = json.loads((folder / "seal.json").read_bytes())
    ledger = folder / "predictions.csv.gz"
    companies = folder / "companies.json"
    if (seal["development"] is not development or seal["protocolSha"] != PROTOCOL or seal["rule"] != RULE
            or seal.get("gapSha") != GAPS or seal.get("partitionSha") != PARTITIONS or seal.get("ijrSha") != digest(ijr)
            or seal["companiesSha"] != digest(companies) or seal["ledgerSha"] != digest(ledger)
            or seal["spySha"] != digest(spy) or digest(market / "pool.json") != seal["rosterSha"]
            or seal["rosterSha"] != (PLAN if development else POOL)):
        raise ValueError("changed_forecast_seal")
    for day, fingerprint in seal["periods"].items():
        if digest(si / ("develop" if development else "holdout") / (day + ".json.gz")) != fingerprint:
            raise ValueError("changed_finra_data")
    entries = json.loads(companies.read_bytes())
    rows = read_ledger(ledger)
    verify(rows, entries, development)
    verify_batches(si, rows)
    if seal["grid"] != sorted(set(rows.signal)) or set(seal["periods"]) != set(rows.settlement):
        raise ValueError("changed_schedule")
    compared = predict(rows)
    keys = ["candidate", *(k+"Removed" for k in BLOCKS)]
    if (not np.allclose(compared.score, rows.score, atol=1e-11, rtol=0)
            or not compared[keys].equals(rows[keys]) or len(rows) != seal["rows"]):
        raise ValueError("ranking_mismatch")
    for info in entries:
        path = market / "market" / (info["symbol"] + ".csv")
        if (path.is_file() and digest(path) != info.get("priceSha")) or (not path.is_file() and info.get("priceSha")):
            raise ValueError("market_changed")
        if "factsSha" in info:
            facts = market / "facts" / ("CIK" + info["cik"] + ".json.gz")
            if sha256(gzip.decompress(facts.read_bytes())).hexdigest() != info["factsSha"]:
                raise ValueError("filings_changed")
    return rows, entries, seal


def security(path: Path) -> dict:
    series, dividends, _ = read_prices(path, path.stem)
    if not series:
        return {}
    return {b.sessionDate: (b.open, b.close, dividends[b.sessionDate]) for b in series.bars}


def returns(tape: dict, sessions: tuple[date, ...]) -> tuple | None:
    if not sessions or any(t not in tape for t in sessions):
        return None
    opening, close = tape[sessions[0]][0], tape[sessions[-1]][1]
    return opening, close, (close - opening) / opening * 100, sum(tape[t][2] for t in sessions[1:]) / opening * 100


def price(rows: pd.DataFrame, market: Path, funds: dict, grid: tuple[int, ...]) -> pd.DataFrame:
    windows = {str(DAYS[i]): DAYS[i+1:i+21] for i in grid}
    if set(rows.signal) != set(windows) or any(len(days) != 20 for days in windows.values()):
        raise ValueError("wrong_price_calendar")
    values = []
    for ticker, data in rows.groupby("symbol", sort=True):
        tape = security(market / "market" / (ticker + ".csv"))
        for r in data.itertuples():
            span = windows[r.signal]
            if not np.isclose(tape[date.fromisoformat(r.signal)][1], r.price, atol=1e-9, rtol=0):
                raise ValueError("changed_anchor_price")
            entry = returns(tape, span)
            outcome = {"signal": r.signal, "group": r.group, "cik": r.cik, "horizon": 20,
                       "entry": str(span[0]), "exit": str(span[-1]), "status": "complete" if entry else "missing"}
            for k, v in zip(("open", "close", "move", "dividendPct"), entry or (None,) * 4, strict=True):
                outcome[k] = v
            for key, fund in funds.items():
                index = returns(fund, span)
                if index is None:
                    raise ValueError("missing_index_prices")
                outcome[key+"Move"], outcome[key+"DividendPct"] = index[2:]
            values.append(outcome)
    frame = rows.merge(pd.DataFrame(values), on=ASSETS, how="left", validate="one_to_one")
    if frame.status.isna().any() or len(frame) != len(rows):
        raise ValueError("missing_outcome_row")
    return frame


def portfolios(df: pd.DataFrame, funds: dict, grid: tuple[int, ...]) -> tuple[dict, pd.DataFrame]:
    span = DAYS[grid[0]+1:grid[-1]+21]
    passive = {}
    for key, tape in funds.items():
        result = returns(tape, span)
        if not result:
            raise ValueError("missing_passive_benchmark")
        passive[key+"Hold"] = result[2] + result[3]
    scenarios = {}
    for name, fee, borrow in (("zero", 0., 0.), ("base", ROUND_TRIP_PCT, BORROW_PCT), ("stress", .4, 6.)):
        daily = book_days(df, fee, borrow)
        values = {k: cumulate(daily[k])["netPct"] for k in BOOKS}
        values.update({k: value-fee for k, value in passive.items()})
        scenarios[name] = values
    days = book_days(df)
    result = {
        "summary": compare(df), "netPct": scenarios["base"], "costs": scenarios, "intervals": paired(days),
        "years": short_years(df, days), "start": str(span[0]), "end": str(span[-1]),
        "drawdownPct": {k: cumulate(days[k])["drawdownPct"] for k in BOOKS},
        "shorts": {k: shorts(df, k) for k in ("candidate", "original")},
    }
    return result, days


def coverage(frame: pd.DataFrame, issuers: list[dict]) -> dict:
    reasons = Counter()
    for c in issuers:
        reasons.update(c["coverage"])
    if reasons["eligible"] != len(frame):
        raise ValueError("incorrect_number_of_signals")
    active = set(frame.cik)
    dates = []
    for (signal, group), records in frame.groupby(KEYS, sort=True):
        stats = dict(day=signal, group=group, n=len(records))
        for tag in ("original", "candidate"):
            stats[tag] = [int(records[tag].eq(side).sum()) for side in ("bearish", "bullish", "neutral")]
        dates.append(stats)
    return {
        "candidates": len(issuers), "statuses": dict(Counter(c["status"] for c in issuers)),
        "planned": sum(reasons.values()), "reasons": dict(reasons), "eligible": len(frame),
        "issuers": len(active), "former": sum(c["cik"] in active and all(b for a, b in c["membership"]) for c in issuers),
        "missing": int(frame.status.ne("complete").sum()),
        "matched": all(d["original"] == d["candidate"] for d in dates), "quotas": dates,
        "interest": dict(Counter(frame.interestStatus)),
    }


def bounds(frame: pd.DataFrame) -> dict:
    scores = {}
    known = frame.status.eq("complete")
    for key in ("original", "candidate"):
        side = frame[key]
        called = side.ne("neutral")
        bear = side.eq("bearish")
        right = (bear & (frame.move < 0)) | (side.eq("bullish") & (frame.move > 0))
        scores[key] = {}
        for tag, subset in [("bear", bear), ("bull", side.eq("bullish")), ("all", called)]:
            n, hits, unknown = int(subset.sum()), int((subset & right).sum()), int((subset & ~known).sum())
            scores[key][tag] = dict(n=n, hits=hits, unknown=unknown, low=100*hits/n if n else None,
                                    high=100*(hits + unknown)/n if n else None)
    return scores


def evaluate(large: Path, small: Path, si: Path, ledger: Path, output: Path, development: bool = False):
    root = large if development else small
    spy = large / "market/SPY.csv"
    ijr = small / "market/IJR.csv"
    grid = HISTORY if development else GRID
    scores, issuers, seal = unseal(ledger, root, si, spy, ijr, development)
    funds = {"spy": security(spy), "ijr": security(ijr)}
    live = scores[scores.signal == str(THROUGH)]
    frame = price(scores[scores.signal != str(THROUGH)], root, funds, grid)
    available = coverage(frame, issuers)
    output.mkdir(exist_ok=False, parents=True, mode=0o700)
    save_table(frame, output / "outcomes.csv.gz")
    save_table(live, output / "waiting.csv.gz")
    report = {
        "rule": RULE, "through": str(THROUGH), "development": development, "cover": available,
        "protocolSha": PROTOCOL, "ledgerSha": seal["ledgerSha"], "outcomeSha": digest(output / "outcomes.csv.gz"),
        "snapshotSha": digest(output / "waiting.csv.gz"), "snapshotCount": len(live),
        "ijrSha": seal["ijrSha"], "bounds": bounds(frame), "passed": False,
    }
    # A single unpriced name prevents full-period performance claims. For a description
    # only, keep the same complete dates across both cohorts and every active book.
    gaps = frame[frame.status != "complete"]
    complete = frame[~frame.signal.isin(gaps.signal)]
    report["missing"] = gaps[[*ASSETS, "symbol", "entry", "exit", "original", "candidate"]].to_dict(orient="records")
    report["gapDates"] = sorted(gaps.signal.unique().tolist())
    report["allDays"] = len(grid)
    report["diagnosticOnly"] = development or bool(len(gaps))
    retained = complete.signal.nunique()
    if retained >= 12 and set(complete.signal.str[:4]) == set(frame.signal.str[:4]):
        result, days = portfolios(complete, funds, grid)
        days.to_csv(output / "daily.csv", lineterminator="\n")
        report["overall"] = result
        report["evidence"] = evidence(complete, days)
        if not development:
            report["groups"] = {g: portfolios(sample, funds, grid)[0] for g, sample in complete.groupby("group")}
            report["sensitivity"] = {str(span): paired(days, span) for span in (1, 6)}
            report["gates"] = gates(result, report["groups"], available)
            report["passed"] = report["gates"]["passed"]
    write_json(output / "report.json", report)
    print("Checked", len(frame), "outcomes", available["missing"], "missing", "passed:", report["passed"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("large", "small", "interest", "ledger", "output"):
        cli.add_argument(key, type=Path)
    cli.add_argument("--development", action="store_true")
    args = cli.parse_args()
    evaluate(args.large, args.small, args.interest, args.ledger, args.output, args.development)
