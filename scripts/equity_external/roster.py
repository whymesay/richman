"""Reconstruct IWM's publicly reported US equity holdings from SEC N-PORT. No return data."""

import argparse
import csv
import gzip
import json
import re
import unicodedata
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from xml.etree import ElementTree

from backend.company_financials import CATALOG_CIKS
from scripts.equity_bear.collect import companies
from scripts.equity_bear.population import bucket, prior
from scripts.equity_oos.panel import ROSTER, digest, write_json
from scripts.equity_oos.rosters import read
from scripts.equity_oos.transfer import check_issuers

SEARCH = "a6b52d125a72613e9cab5fc2d6d60e3912ac9813696d70284a715fb3d8d26c98"
MAPPING = "b235b6a929556f29c0a03dc086bd005e2c802aa3cf2e99e2323a58adf81bf2ad"
FILTER = {"assetCat": "EC", "payoffProfile": "Long", "curCd": "USD", "invCountry": "US",
          "units": "NS", "isRestrictedSec": "N"}


def canonical(name: str) -> str:
    letters = unicodedata.normalize("NFKD", name.casefold()).encode("ascii", "ignore").decode()
    omit = r"\b(?:the|inc|incorporated|corporation|company|co|corp|limited|ltd|llc|plc|cl [a-z]|class [a-z]|lp|delaware)\b"
    return re.sub("[^a-z0-9]", "", re.sub(omit, "", letters).replace("&", "and"))


def mapping(path: Path):
    entries = [r for r in read(path) if r["Exchange"] in ("NYSE", "Nasdaq") and re.fullmatch("[A-Z]{1,5}", r["Ticker"])]
    ciks = Counter(r["CIK"] for r in entries)
    keys = Counter(canonical(r["Name"]) for r in entries)
    symbols = Counter(r["Ticker"] for r in entries)
    return {key: r for r in entries if len(key := canonical(r["Name"])) >= 5 and keys[key] == 1
            and ciks[r["CIK"]] == 1 and symbols[r["Ticker"]] == 1}


def reports(sources: Path) -> list[dict]:
    search = sources / "search.json"
    if digest(search) != SEARCH:
        raise ValueError("sec_search_changed")
    entries = [x["_source"] for x in json.loads(search.read_bytes())["hits"]["hits"]]
    rows = sorted([e for e in entries if e["form"] == "NPORT-P"], key=lambda r: r["file_date"])
    if (len(rows) != 29 or len(set(r["period_ending"] for r in rows)) != 29
            or any(r["ciks"] != ["0001100663"] or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", r["adsh"])
                   or r["period_ending"] > r["file_date"] for r in rows)):
        raise ValueError("incorrect_fund_manifest")
    return rows


def securities(src: Path, report: dict) -> list[tuple[str, str]]:
    root = ElementTree.fromstring(gzip.decompress(src.read_bytes()))
    if (root.findtext(".//{*}regCik") != "0001100663" or root.findtext(".//{*}seriesId") != "S000004344"
            or root.findtext(".//{*}repPdDate") != report["period_ending"]
            or root.findtext(".//{*}submissionType") != "NPORT-P"):
        raise ValueError("wrong_fund")
    data = []
    for holding in root.findall(".//{*}invstOrSec"):
        if not all(holding.findtext("{*}"+k) == value for k, value in FILTER.items()):
            continue
        isin = holding.find("{*}identifiers/{*}isin")
        code = isin.get("value", "") if isin is not None else ""
        data.append((holding.findtext("{*}name", ""), code))
    return data


def build(large: Path, mid: Path, small: Path, sources: Path, dest: Path):
    used = prior(large, mid) + companies(small)
    old_ciks = set(CATALOG_CIKS.values()) | {r["cik"] for r in used}
    old = {k.split(":")[1] for k in CATALOG_CIKS} | {r["symbol"] for r in used}
    if digest(large / "mapping.csv") != MAPPING or digest(large / "roster.csv") != ROSTER:
        raise ValueError("mapping_changed")
    old.update(r["ticker"] for r in read(large / "roster.csv"))
    old.update(r["oldSymbol"] for r in read(small / "identities.csv"))
    lookup = mapping(large / "mapping.csv")
    entries = reports(sources)
    population = {}
    totals, audit = [], []
    for i, e in enumerate(entries):
        file = sources / (e["period_ending"] + ".xml.gz")
        rows = securities(file, e)
        names = Counter(canonical(name) for name, _ in rows)
        ids = Counter(isin for _, isin in rows)
        start = str(date.fromisoformat(e["file_date"]) + timedelta(days=1))
        end = str(date.fromisoformat(entries[i+1]["file_date"]) + timedelta(days=1)) if i+1 < len(entries) else ""
        counts = Counter()
        for name, isin in rows:
            key = canonical(name)
            r = lookup.get(key, {})
            ticker, cik = r.get("Ticker"), r.get("CIK")
            if not re.fullmatch("[A-Z]{2}[A-Z0-9]{9}[0-9]", isin) or ids[isin] != 1 or names[key] != 1:
                reason = "ambiguous"
            elif not r:
                reason = "noUniqueListing"
            elif ticker in old or cik in old_ciks:
                reason = "previous"
            else:
                reason = "included"
                if cik not in population:
                    population[cik] = dict(cik=cik, symbol=ticker, group=bucket(cik), name=r["Name"], membership=[])
                population[cik]["membership"].append([start, end])
            audit.append([e["file_date"], e["adsh"], name, isin, ticker, cik, reason])
            counts[reason] += 1
        totals.append(dict(filed=e["file_date"], asof=e["period_ending"], accession=e["adsh"],
                           sha=digest(file), n=len(rows), counts=dict(counts)))
    pool = sorted(population.values(), key=lambda r: r["symbol"])
    check_issuers(used, pool)
    dest.mkdir(mode=0o700, exist_ok=False, parents=True)
    write_json(dest / "filings.json", totals)
    write_json(dest / "pool.json", pool)
    with (dest / "identities.csv").open("x", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["filed", "accession", "holding", "isin", "symbol", "cik", "status"])
        writer.writerows(audit)
    print(len(pool), dict(Counter(c["group"] for c in pool)), dict(Counter(a[-1] for a in audit)))
    print(digest(dest / "pool.json"), digest(dest / "identities.csv"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for k in ("large", "mid", "small", "sources", "output"):
        cli.add_argument(k, type=Path)
    args = cli.parse_args()
    build(args.large, args.mid, args.small, args.sources, args.output)
