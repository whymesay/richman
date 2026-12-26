"""Collect public raw data into a separate folder, never the production research store."""

import argparse
import gzip
import json
import logging
import os
import random
import time
from datetime import timedelta
from pathlib import Path

import httpx

from scripts.equity_oos.panel import THROUGH, digest

POOL = "9d16796118ce80acc2eca6260a3b5101bcf9918a528a0619c5e91c54dec46e02"
MANIFEST = "4f66dbb5fb39df104594d52507f280d486ee7458351939599e0a546067060535"
FIELDS = ["Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"]


def companies(folder: Path) -> list[dict]:
    path = folder / "pool.json"
    if digest(path) != POOL or digest(folder / "identities.csv") != MANIFEST:
        raise ValueError("unknown_bear_cohort")
    return json.loads(path.read_bytes())


def store(path: Path, content: bytes) -> None:
    if path.exists():
        if path.read_bytes() != content:
            raise ValueError("cannot_replace_history")
        return
    part = path.with_suffix(path.suffix + ".part")
    with part.open("xb") as out:
        out.write(content)
    part.rename(path)


def tape(folder: Path, symbol: str):
    import yfinance

    vendor_symbol = symbol.replace(".", "-")
    ticker = yfinance.Ticker(vendor_symbol)
    data = ticker.history(start="2011-01-01", end=(THROUGH + timedelta(days=1)).isoformat(), interval="1d",
                          actions=True, auto_adjust=False, timeout=22)
    if data.empty or not set(FIELDS).issubset(data.columns):
        raise ValueError("empty_price_file")
    meta = ticker.history_metadata
    kind = "ETF" if symbol == "IJR" else "EQUITY"
    if (meta.get("currency") != "USD" or meta.get("symbol") != vendor_symbol or meta.get("instrumentType") != kind
            or meta.get("exchangeTimezoneName") != "America/New_York"):
        raise ValueError("wrong_yahoo_identity")
    doc = {k: meta.get(k) for k in ("symbol", "shortName", "longName", "currency", "exchangeName",
                                     "instrumentType", "exchangeTimezoneName")}
    store(folder / (symbol + ".meta"), json.dumps(doc).encode())
    store(folder / (symbol + ".csv"), data[FIELDS].to_csv(index_label="Date").encode())


def filings(client: httpx.Client, path: Path, cik: str):
    response = client.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
    response.raise_for_status()
    data = response.json()
    if str(data["cik"]).zfill(10) != cik or not isinstance(data["facts"], dict):
        raise ValueError("wrong_sec_identity")
    store(path, gzip.compress(response.content, compresslevel=2, mtime=0))


def acquire(folder: Path, kind: str) -> None:
    pool = companies(folder)
    random.Random(20261226).shuffle(pool)
    if kind == "market":
        import yfinance
        yfinance.config.debug.hide_exceptions = False
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        pool.insert(0, {"symbol": "IJR"})
    agent = os.environ.get("RICHMAN_SEC_USER_AGENT") or "Richman/1.0 local US equity research (public CompanyFacts)"
    target = folder / kind
    target.mkdir(mode=0o700, exist_ok=True)
    with httpx.Client(timeout=34, headers={"User-Agent": agent, "Accept-Encoding": "gzip, deflate"}) as client:
        for n, item in enumerate(pool, start=1):
            symbol = item["symbol"]
            path = target / (symbol + ".csv" if kind == "market" else "CIK" + item["cik"] + ".json.gz")
            if path.exists():
                continue
            time.sleep(1 if kind == "market" else 2)
            try:
                if kind == "market":
                    tape(target, symbol)
                else:
                    filings(client, path, item["cik"])
                print(n, symbol, "saved", flush=True)
            except (OSError, KeyboardInterrupt):
                raise
            except Exception as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                print(n, symbol, "unavailable", type(exc).__name__, status, flush=True)
                if (status in (403, 429, 503) or "ratelimit" in type(exc).__name__.lower()
                        or "429" in str(exc) or str(exc) == "cannot_replace_history"):
                    raise RuntimeError("data_source_paused") from None


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("source", choices=("market", "facts"))
    args = cli.parse_args()
    acquire(args.folder, args.source)
