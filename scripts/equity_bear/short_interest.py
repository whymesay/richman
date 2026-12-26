"""Rebuild the public, twice-monthly FINRA short position archive. No order/trade data."""

import argparse
import gzip
import json
import time
from datetime import date
from pathlib import Path

import httpx

ENDPOINT = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
FIELDS = ("settlementDate", "symbolCode", "issueName", "marketClassCode", "currentShortPositionQuantity",
          "previousShortPositionQuantity", "averageDailyVolumeQuantity", "daysToCoverQuantity",
          "stockSplitFlag", "revisionFlag")


def dates(path: Path) -> list[str]:
    info = json.loads(path.read_bytes())
    if info["datasetName"].lower() != "consolidatedshortinterest" or info["partitionFields"] != ["settlementDate"]:
        raise ValueError("wrong_dataset")
    days = sorted(date.fromisoformat(r["partitions"][0]).isoformat() for r in info["availablePartitions"])
    if len(set(days)) != len(days):
        raise ValueError("duplicate_settlement")
    return days


def download(client: httpx.Client, day: str, symbols: list[str]) -> list[dict]:
    query = {"compareFilters": [{"compareType": "EQUAL", "fieldName": "settlementDate", "fieldValue": day}],
             "domainFilters": [{"fieldName": "symbolCode", "values": symbols}], "limit": 5000}
    response = client.post(ENDPOINT, json=query, headers={"Accept": "application/json"})
    response.raise_for_status()
    raw = response.json()
    permitted = set(symbols)
    if (not raw or len(raw) != int(response.headers["record-total"])
            or any(r["symbolCode"] not in permitted or r["settlementDate"] != day for r in raw)):
        raise ValueError("short_interest_scope")
    return sorted(({c: r[c] for c in FIELDS} for r in raw), key=lambda x: (x["symbolCode"], x["issueName"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("partitions", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("pools", type=Path, nargs="+")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    symbols = sorted({s for p in args.pools for r in json.loads(p.read_bytes())
                      for s in r.get("aliases", [r["symbol"]])})
    args.output.mkdir(exist_ok=True, parents=True, mode=0o700)
    with httpx.Client(timeout=35) as client:
        for d in dates(args.partitions):
            if not str(args.start) <= d <= str(args.end):
                continue
            path = args.output / (d + ".json.gz")
            if path.exists():
                continue
            time.sleep(1.2)
            data = download(client, d, symbols)
            with path.open("xb") as out:
                body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
                out.write(gzip.compress(body, mtime=0))
            print(d, len(data), flush=True)


if __name__ == "__main__":
    main()
