"""One-shot audit of the new, sealed 196-stock forecast. No scheduler or service writes."""

import argparse
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

from backend.market import current_price_session
from scripts.equity_oos.forward_check import SPY_AT_SIGNAL, WINDOW, check_prices
from scripts.equity_oos.forward_review import dividend_pct, fetch
from scripts.equity_oos.metrics import compare
from scripts.equity_oos.panel import THROUGH, digest, write_json

from .collect import FIELDS, store
from .panel import read_ledger
from .settle import bounds
from .statistics import BOOKS, book_days

WAITING = "d4f2244cae8e245ff3d387809eb2ab15bff50742d9bb40ce7eb90ac32d0f6786"
ETFS = {"SPY": SPY_AT_SIGNAL, "IJR": 134.30999755859375}


def locked(path: Path):
    if digest(path) != WAITING:
        raise ValueError("changed_breadth_snapshot")
    frame = read_ledger(path)
    if (len(frame) != 196 or not frame.signal.eq(str(THROUGH)).all() or frame.cik.duplicated().any()
            or frame.symbol.duplicated().any() or not frame.symbol.str.fullmatch(r"[A-Z][A-Z.]{0,9}").all()
            or set(frame.symbol).intersection(ETFS) or set(frame.columns).intersection({"entry", "exit", "move"})):
        raise ValueError("invalid_breadth_snapshot")
    return frame


def retrieve(symbol: str, last, path: Path):
    if symbol != "IJR":
        fetch(symbol, last, path)
        return
    import yfinance
    ticker = yfinance.Ticker("IJR")
    series = ticker.history(start=THROUGH.isoformat(), end=(last + timedelta(days=1)).isoformat(),
                            interval="1d", auto_adjust=False, actions=True, timeout=18)
    meta = ticker.history_metadata
    if (series.empty or meta.get("instrumentType") != "ETF" or meta.get("symbol") != symbol
            or meta.get("exchangeTimezoneName") != "America/New_York" or meta.get("currency") != "USD"
            or not set(FIELDS) <= set(series.columns) or series[FIELDS].isna().any().any()):
        raise ValueError("unverified_benchmark")
    store(path, series[FIELDS].to_csv(index_label="Date").encode())


def grade(path: Path, symbol: str, anchor: float, now: datetime) -> dict:
    state, move = check_prices(path, symbol, anchor, now)
    cash = dividend_pct(path) if state == "complete" else None
    return {"status": "missingDividend" if state == "complete" and cash is None else state,
            "move": move, "dividendPct": cash}


def evaluate(rows: pd.DataFrame, funds: dict):
    full = rows.status.eq("complete")
    # Count only verified price moves when bounding the accuracy of unpriced positions.
    bounds_input = rows.assign(move=pd.to_numeric(rows.move).where(full))
    report = {
        "state": "incomplete", "n": len(rows), "snapshotSha": WAITING, "entry": str(WINDOW[1]),
        "exit": str(WINDOW[-1]), "funds": funds, "statuses": rows.status.value_counts().to_dict(),
        "bounds": bounds(bounds_input), "netPct": None, "summary": None,
    }
    if not full.all() or any(funds[k]["status"] != "complete" for k in ETFS):
        return report
    settled = rows.assign(entry=report["entry"], exit=report["exit"])
    for symbol in ETFS:
        settled[symbol.lower()+"Move"] = funds[symbol]["move"]
        settled[symbol.lower()+"DividendPct"] = funds[symbol]["dividendPct"]
    daily = book_days(settled).iloc[0]
    return dict(report, state="complete", netPct={k: float(daily[k]) for k in BOOKS}, summary=compare(settled))


def review(path: Path, destination: Path, now: datetime, prices: Path | None = None):
    frozen = locked(path)
    last = current_price_session("equity", now, completed_equity=True)
    if last < WINDOW[-1]:
        return {"state": "waiting", "last": str(last), "entry": str(WINDOW[1]), "exit": str(WINDOW[-1]),
                "n": len(frozen), "snapshotSha": WAITING}
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    targets = {**ETFS, **dict(zip(frozen.symbol, frozen.price, strict=True))}
    folder = prices if prices else destination / "market"
    failures = {}
    if prices is None:
        folder.mkdir(mode=0o700)
        consecutive = 0
        for i, symbol in enumerate(targets):
            if i:
                time.sleep(1)
            try:
                retrieve(symbol, last, folder / (symbol+".csv"))
                consecutive = 0
            except Exception as exc:
                failures[symbol] = type(exc).__name__
                consecutive += 1
                if (symbol in ETFS or consecutive >= 5 or "ratelimit" in type(exc).__name__.lower()
                        or "429" in str(exc)):
                    break
    values = {s: grade(folder / (s+".csv"), s, price, now) for s, price in targets.items()}
    frame = frozen.join(pd.DataFrame([values[s] for s in frozen.symbol]))
    report = evaluate(frame, {k: values[k] for k in ETFS})
    report.update(last=str(last), failures=failures)
    frame[["symbol", "cik", "group", "signal", "original", "candidate", "score", "status", "move", "dividendPct"]].to_csv(
        destination / "decisions.csv", index=False)
    write_json(destination / "report.json", report)
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--prices", type=Path, help="Use an offline directory of Yahoo daily CSVs, including SPY and IJR")
    args = cli.parse_args()
    print(json.dumps(review(args.snapshot, args.output, datetime.now(UTC), args.prices), ensure_ascii=False, indent=2))
