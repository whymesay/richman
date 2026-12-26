"""Build the fresh historical S&P 600 roster *without* opening any prices or outcomes."""

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from backend.company_financials import CATALOG_CIKS
from scripts.equity_oos.panel import PLAN, digest
from scripts.equity_oos.rosters import read
from scripts.equity_oos.transfer import SECOND, check_issuers

# Reused symbols, conflicting CIKs, capital restructurings, additional share classes.
AMBIGUOUS = frozenset("CAMP CUB ETH VG RPT SUPN UNIT WOLF WW".split())
SECONDARY = frozenset({"CENTA", "RUSHB", "CWEN.A"})
RENAMED = dict(s.split(">") for s in (
    "NYMT>ADAM EXPI>AGNT ATGE>CVSA AXL>DCH BHLB>BBT CSWI>CSW FDP>DMC SJW>HTO IAC>PPLI KAR>OPLN MSGS>MSGK"
).split())


def bucket(cik: str) -> str:
    if not re.fullmatch(r"[0-9]{10}", cik):
        raise ValueError("invalid_issuer")
    return "A" if sha256(("richman-fresh-" + cik).encode()).digest()[0] < 128 else "B"


def prior(large: Path, mid: Path) -> list[dict]:
    if digest(large / "pool.json") != PLAN or digest(mid / "pool.json") != SECOND:
        raise ValueError("wrong_prior_universe")
    return [issuer for root in (large, mid) for issuer in json.loads((root / "pool.json").read_bytes())]


def membership(small: Path) -> tuple[dict, dict, dict]:
    current = {r["ticker"]: r for r in read(small / "sp600_current.csv")}
    starts = {r["ticker"]: r["effective_date"] for r in read(small / "sp600_seed.csv")}
    intervals = defaultdict(list)
    names = {}
    last = ""
    for r in read(small / "sp600_changes.csv"):
        ticker, day = r["ticker"], r["date"]
        if day < last:
            raise ValueError("unordered_index_change")
        last = day
        if r["name"]:
            names[ticker] = r["name"]
        if r["action"] == "added" and ticker not in starts:
            starts[ticker] = day
        elif r["action"] == "removed" and ticker in starts and starts[ticker] <= day:
            intervals[ticker].append([starts.pop(ticker), day])
        else:
            raise ValueError("index_change_mismatch")
    if set(starts) != set(current):
        raise ValueError("last_roster_mismatch")
    for ticker, start in starts.items():
        intervals[ticker].append([start, ""])
    return current, intervals, names


def roster(large: Path, mid: Path, small: Path, output: Path) -> None:
    old = prior(large, mid)
    old_ids = set(CATALOG_CIKS.values()) | {r["cik"] for r in old}
    old_tickers = {r["symbol"] for r in old} | {k.split(":")[1] for k in CATALOG_CIKS}
    old_tickers.update(r["ticker"] for r in read(large / "roster.csv"))
    mapping = {r["Ticker"].replace("-", "."): r for r in read(large / "mapping.csv")}
    current, intervals, names = membership(small)
    pool, audit = {}, []
    for ticker in sorted(intervals):
        info = current.get(ticker, {})
        cik = info.get("cik") or mapping.get(ticker, {}).get("CIK")
        canonical = RENAMED.get(ticker, ticker)
        reason = "included"
        if ticker in old_tickers or canonical in old_tickers or cik in old_ids:
            reason = "prior"
        elif ticker in AMBIGUOUS:
            reason = "identity"
        elif ticker in SECONDARY:
            reason = "secondary"
        elif not cik:
            reason = "unmapped"
        elif canonical != ticker:
            if current.get(canonical, {}).get("cik") != cik:
                raise ValueError("alias_cik_conflict")
            reason = "alias"
        audit.append([ticker, canonical, cik, reason])
        if reason not in ("included", "alias"):
            continue
        if cik not in pool:
            entry = current.get(canonical, {})
            pool[cik] = dict(symbol=canonical, cik=cik, group=bucket(cik),
                             name=entry.get("name") or names.get(ticker) or mapping[ticker]["Name"],
                             sector=entry.get("gics_sector") or "Unclassified", membership=[], aliases=[])
        issuer = pool[cik]
        if canonical != issuer["symbol"]:
            raise ValueError("duplicate_issuer")
        issuer["membership"].extend(intervals[ticker])
        issuer["aliases"].append(ticker)
    proposed = sorted(pool.values(), key=lambda r: r["symbol"])
    for issuer in proposed:
        issuer["membership"].sort()
        if issuer["symbol"] not in issuer["aliases"]:
            raise ValueError("missing_tape")
    check_issuers(old, proposed)
    output.mkdir(mode=0o700, exist_ok=False, parents=True)
    with (output / "identities.csv").open("x", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["oldSymbol", "symbol", "cik", "status"])
        writer.writerows(audit)
    (output / "pool.json").write_text(json.dumps(proposed, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(audit), dict(Counter(row[-1] for row in audit)), len(proposed), dict(Counter(p["group"] for p in proposed)))
    print(digest(output / "pool.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("large", "mid", "small", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    roster(args.large, args.mid, args.small, args.output)
