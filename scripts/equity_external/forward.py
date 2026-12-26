"""Check the unresolved three-method snapshot once after expiration. No refitting or early outcomes."""

import argparse
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

from backend.market import current_price_session
from scripts.equity_bear.collect import FIELDS, store
from scripts.equity_bear.forward import grade, retrieve
from scripts.equity_bear.panel import read_ledger
from scripts.equity_bear.settle import bounds
from scripts.equity_oos.forward_check import WINDOW
from scripts.equity_oos.metrics import counts
from scripts.equity_oos.panel import THROUGH, digest, write_json

from .metrics import BENCHMARKS, PORTFOLIOS, SCENARIOS, books
from .panel import STRATEGIES
from .snapshot import verify


def validate(snapshot: Path, seal_sha: str) -> tuple[dict, pd.DataFrame]:
    path, manifest = snapshot/"waiting.csv.gz", snapshot/"seal.json"
    if digest(manifest) != seal_sha:
        raise ValueError("snapshot_manifest_changed")
    notice = json.loads(manifest.read_bytes())
    if (notice["snapshotSha"] != digest(path) or notice["signal"] != str(THROUGH)
            or notice["entry"] != str(WINDOW[1]) or notice["exit"] != str(WINDOW[-1])
            or set(notice["anchors"]) != {k.upper() for k in BENCHMARKS}):
        raise ValueError("future_file_changed")
    frame = read_ledger(path)
    verify(frame)
    if len(frame) != notice["n"] or set(frame.symbol).intersection(notice["anchors"]):
        raise ValueError("changed_issuers")
    return notice, frame


def collect_iwm(last, path):
    import yfinance
    ticker = yfinance.Ticker("IWM")
    data = ticker.history(start=THROUGH.isoformat(), end=(last + timedelta(days=1)).isoformat(),
                          interval="1d", auto_adjust=False, actions=True, timeout=18)
    meta = ticker.history_metadata
    if (data.empty or meta.get("symbol") != "IWM" or meta.get("instrumentType") != "ETF"
            or meta.get("currency") != "USD" or meta.get("exchangeTimezoneName") != "America/New_York"
            or not set(FIELDS) <= set(data) or data[FIELDS].isna().any().any()):
        raise ValueError("bad_iwm_history")
    store(path, data[FIELDS].to_csv(index_label="Date").encode())


def evaluate(frame: pd.DataFrame, benchmarks: dict) -> dict:
    result = {"state": "incomplete", "start": str(WINDOW[1]), "end": str(WINDOW[-1]),
              "coverage": frame.status.value_counts().to_dict(), "benchmarks": benchmarks, "summary": None, "netPct": None}
    known = frame.status.eq("complete")
    scored = frame.assign(move=pd.to_numeric(frame.move).where(known), entry=str(WINDOW[1]), exit=str(WINDOW[-1]))
    result["bounds"] = {k: bounds(scored.assign(candidate=scored[k]))["candidate"] for k in STRATEGIES}
    if not known.all() or any(benchmarks[k.upper()]["status"] != "complete" for k in BENCHMARKS):
        return result
    for name in BENCHMARKS:
        point = benchmarks[name.upper()]
        scored[name+"Move"] = point["move"]
        scored[name+"DividendPct"] = point["dividendPct"]
    result["state"] = "complete"
    result["summary"] = {key: counts(scored, key) for key in STRATEGIES}
    result["netPct"] = {}
    for name, (fee, borrow) in SCENARIOS.items():
        point = books(scored, fee, borrow).iloc[0]
        result["netPct"][name] = {key: float(point[key]) for key in PORTFOLIOS}
    return result


def review(snapshot, seal_sha, destination, now, prices=None):
    notice, frame = validate(snapshot, seal_sha)
    last = current_price_session("equity", now, completed_equity=True)
    if last < WINDOW[-1]:
        return {"state": "waiting", "last": str(last), "entry": notice["entry"], "exit": notice["exit"],
                "snapshotSha": notice["snapshotSha"], "n": notice["n"]}
    destination.mkdir(mode=0o700, exist_ok=False, parents=True)
    folder = prices if prices else destination/"market"
    symbols = {**notice["anchors"], **dict(zip(frame.symbol, frame.price, strict=True))}
    errors = {}
    if prices is None:
        folder.mkdir(mode=0o700)
        failed = 0
        for i, symbol in enumerate(symbols):
            if i:
                time.sleep(1.15)
            path = folder/(symbol+".csv")
            try:
                if symbol == "IWM":
                    collect_iwm(last, path)
                else:
                    retrieve(symbol, last, path)
                failed = 0
            except Exception as exc:
                errors[symbol] = type(exc).__name__
                failed += 1
                if (symbol in notice["anchors"] or failed >= 5 or "ratelimit" in type(exc).__name__.lower()
                        or "429" in str(exc)):
                    break
    marks = {s: grade(folder / (s+".csv"), s, price, now) for s, price in symbols.items()}
    data = frame.join(pd.DataFrame([marks[s] for s in frame.symbol]))
    report = evaluate(data, {s: marks[s] for s in notice["anchors"]})
    report.update(snapshotSha=notice["snapshotSha"], errors=errors, last=str(last))
    data[["symbol", "cik", "group", "signal", *STRATEGIES, "status", "move", "dividendPct"]].to_csv(
        destination/"decisions.csv", index=False)
    write_json(destination/"report.json", report)
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("seal_sha", help="Expected SHA-256 of the archived snapshot seal.json")
    cli.add_argument("destination", type=Path)
    cli.add_argument("--prices", type=Path, help="Offline daily CSVs including SPY, IJR and IWM")
    args = cli.parse_args()
    print(json.dumps(review(args.snapshot, args.seal_sha, args.destination, datetime.now(UTC), args.prices), indent=2))
