"""Reproduce the two issuer manifests from the archived source CSVs, without using stock returns."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

from backend.company_financials import CATALOG_CIKS

from .panel import PLAN, ROSTER, THROUGH, digest
from .transfer import SECOND, check_issuers

# Use an issuer's single downloaded tape. Never concatenate old and new price series.
RENAMES = dict(pair.split(">") for pair in (
    "WLP>ELV ANTM>ELV NU>ES ZMH>ZBH MHFI>SPGI COH>TPR PCLN>BKNG HCN>WELL CBG>CBRE LUK>JEF KORS>CPRI TMK>GL "
    "HCP>DOC PEAK>DOC JEC>J CTL>LUMN LB>BBWI BLL>BALL FB>META NLOK>GEN SYMC>GEN FBHS>FBIN PKI>RVTY RE>EG "
    "ABC>COR FLT>CPAY FI>FISV MMC>MRSH BK>BNY SATS>ECHO EQR>VMRK PSKY>SKYD"
).split())
AMBIGUOUS = set("DOW DD SNDK Q AA ACT ADT ALTR BEAM BTU DNB FTI IGT NE PLL PX SE STI".split())
SECONDARY_CLASS = {"GOOG", "FOX", "NWS", "UA.C", "UA"}


def read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_pool(path: Path, companies: list[dict], expected: str) -> None:
    with path.open("x", encoding="utf-8") as out:
        json.dump(companies, out, indent=1)
    if digest(path) != expected:
        raise ValueError("roster_hash_changed")


def large_cap(root: Path, mapping: dict, output: Path) -> list[dict]:
    current = {c["Symbol"]: c for c in read(root / "current.csv")}
    intervals = defaultdict(list)
    audit = output / "roster.csv"
    with audit.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["ticker", "company", "start", "end", "symbol", "cik", "reason"])
        for item in read(root / "intervals.csv"):
            start, end = item["start_date"], item["end_date"]
            if start > str(THROUGH) or end and end <= "2014-01-02":
                continue
            old = item["ticker"]
            symbol = RENAMES.get(old, old) if end else old
            code = current.get(symbol, {}).get("CIK") or mapping.get(symbol, {}).get("CIK", "")
            cik = "0000034088" if symbol == "XOM" else code.zfill(10)
            reason = ""
            if old in SECONDARY_CLASS:
                reason = "secondClass"
            elif end and old in AMBIGUOUS:
                reason = "identity"
            elif cik == "0000000000":
                reason = "unmapped"
            elif cik in CATALOG_CIKS.values():
                reason = "prior"
            else:
                intervals[symbol, cik].append([start, end])
            writer.writerow([old, item["company"], start, end, symbol, cik, reason])
    if digest(audit) != ROSTER:
        raise ValueError("large_cap_intervals_changed")
    issuers = []
    for (symbol, cik), periods in sorted(intervals.items()):
        item = current.get(symbol, {})
        name = item.get("Security") or mapping[symbol]["Name"]
        issuers.append({"symbol": symbol, "cik": cik, "name": name,
                        "sector": item.get("GICS Sector", "Unclassified"), "membership": sorted(periods)})
    write_pool(output / "pool.json", issuers, PLAN)
    return issuers


def mid_cap(root: Path, mapping: dict, primary: list[dict], output: Path) -> list[dict]:
    current = {c["ticker"]: c for c in read(root / "sp400_current.csv")}
    symbols = {r["symbol"] for r in primary}
    symbols.update(r["ticker"] for r in read(output / "roster.csv") if r["reason"] in ("prior", "secondClass"))
    excluded = set(CATALOG_CIKS.values()) | {c["cik"] for c in primary}
    intervals = defaultdict(list)
    starts = {r["ticker"]: r["effective_date"] for r in read(root / "sp400_seed.csv")}
    names = {}
    for change in read(root / "sp400_changes.csv"):
        symbol, when = change["ticker"], change["date"]
        if change["name"]:
            names[symbol] = change["name"]
        if change["action"] == "added":
            starts[symbol] = when
        elif change["action"] == "removed":
            start = starts.pop(symbol, None)
            if start and when >= "2022-01-01":
                intervals[symbol].append([start, when])
        else:
            raise ValueError("unknown_index_action")
    for symbol, start in starts.items():
        intervals[symbol].append([start, ""])
    issuers = {}
    with (output / "midcap-identities.csv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["ticker", "cik", "status"])
        for symbol in sorted(intervals):
            cur = current.get(symbol, {})
            cik = cur.get("cik") or mapping.get(symbol, {}).get("CIK", "")
            if symbol in symbols or cik in excluded:
                writer.writerow([symbol, cik, "overlap"])
                continue
            if not cik or symbol in {"SAIL", "WOLF"}:
                writer.writerow([symbol, cik, "identity" if cik else "unmapped"])
                continue
            writer.writerow([symbol, cik, "mapped"])
            issuer = {"symbol": symbol, "cik": cik,
                      "name": cur.get("name") or names.get(symbol) or mapping[symbol]["Name"],
                      "sector": cur.get("gics_sector", "Unclassified"), "membership": intervals[symbol]}
            if cik in issuers:
                previous = issuers[cik]
                if previous["symbol"] in current:
                    issuer, previous = previous, issuer
                issuer["membership"] = sorted(issuer["membership"] + previous["membership"])
            issuers[cik] = issuer
    cohort = sorted(issuers.values(), key=lambda row: row["symbol"])
    check_issuers(primary, cohort)
    write_pool(output / "midcap-pool.json", cohort, SECOND)
    return cohort


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("large", "mid", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    mapping = {c["Ticker"].replace("-", "."): c for c in read(args.large / "mapping.csv")}
    args.output.mkdir(exist_ok=False, parents=True, mode=0o700)
    primary = large_cap(args.large, mapping, args.output)
    secondary = mid_cap(args.mid, mapping, primary, args.output)
    print("Verified", len(primary), "large-cap and", len(secondary), "mid-cap candidates")


if __name__ == "__main__":
    main()
