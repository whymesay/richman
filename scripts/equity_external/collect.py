"""Read-only public issuer feeds. Refuse replacement of any previously archived body."""

import argparse
import json
import logging
import os
import random
import time
from datetime import timedelta
from pathlib import Path

import httpx

from scripts.equity_bear.collect import FIELDS, filings, store, tape
from scripts.equity_oos.panel import THROUGH, digest

POOL = "db480a10d2c324dbbb13913bbbd767536fb629eb40a29ec0213ae5b073464698"
MATCHES = "c41b08094fb08730a14698bf19483241fed19773a4a80315306b37abe4f50769"


def issuers(root: Path):
    path = root / "pool/pool.json"
    if digest(path) != POOL or digest(root / "pool/identities.csv") != MATCHES:
        raise ValueError("unexpected_external_roster")
    return json.loads(path.read_bytes())


def benchmark(folder: Path):
    import yfinance
    ticker = yfinance.Ticker("IWM")
    data = ticker.history(start="2011-01-01", end=(THROUGH + timedelta(days=1)).isoformat(), interval="1d",
                          actions=True, auto_adjust=False, timeout=24)
    meta = ticker.history_metadata
    if (data.empty or meta.get("instrumentType") != "ETF" or meta.get("currency") != "USD"
            or meta.get("symbol") != "IWM" or meta.get("exchangeTimezoneName") != "America/New_York"):
        raise ValueError("unexpected_iwm")
    names = ("symbol", "longName", "shortName", "instrumentType", "exchangeTimezoneName", "currency", "exchangeName")
    store(folder / "IWM.meta", json.dumps({k: meta.get(k) for k in names}).encode())
    store(folder / "IWM.csv", data[FIELDS].to_csv(index_label="Date").encode())


def collect(root: Path, source: str):
    pool = issuers(root)
    random.Random(20261226).shuffle(pool)
    target = root / source
    target.mkdir(exist_ok=True, mode=0o700)
    if source == "market":
        import yfinance
        yfinance.config.debug.hide_exceptions = False
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        if not (target / "IWM.csv").exists():
            benchmark(target)
    agent = os.environ.get("RICHMAN_SEC_USER_AGENT") or "Richman/1.0 local US equity research (public CompanyFacts)"
    with httpx.Client(timeout=36, headers={"User-Agent": agent, "Accept-Encoding": "gzip, deflate"}) as client:
        for pos, issuer in enumerate(pool, start=1):
            symbol, cik = issuer["symbol"], issuer["cik"]
            path = target / (symbol + ".csv" if source == "market" else "CIK" + cik + ".json.gz")
            if path.exists():
                continue
            time.sleep(1.05 if source == "market" else 1.5)
            try:
                if source == "market":
                    tape(target, symbol)
                else:
                    filings(client, path, cik)
                print(pos, symbol, "saved", flush=True)
            except (OSError, KeyboardInterrupt):
                raise
            except Exception as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                print(pos, symbol, "unavailable", type(exc).__name__, status, flush=True)
                if (status in (403, 429, 503) or "ratelimit" in type(exc).__name__.lower()
                        or "429" in str(exc) or str(exc) == "cannot_replace_history"):
                    raise RuntimeError("provider_paused") from None


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("source", choices=["market", "facts"])
    args = cli.parse_args()
    collect(args.root, args.source)
