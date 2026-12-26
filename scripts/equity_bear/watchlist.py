"""Combine the two ungraded samples. Only inputs known by the sealed signal date appear here."""

import argparse
import gzip
import json
from collections import Counter
from datetime import date
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from statistics import fmean

from backend.company_financials import parse_facts
from backend.company_rolling import rolling_years
from backend.company_study import comparable
from backend.equity_composite import RELATIVE_THRESHOLD, consensus, vote
from scripts.equity_oos.panel import AS_OF, DAYS, THROUGH, digest

from .audit import prices, require, tables
from .dispersion import estimate
from .publish import save

VOTES = ("trend", "strength", "operations", "valuation")
SIDES = ("bearish", "bullish", "neutral")
HASHES = {
    "small": "d4f2244cae8e245ff3d387809eb2ab15bff50742d9bb40ce7eb90ac32d0f6786",
    "iwm": "fa657829f61b1274de001044668b87ddfeb9f05b5c3194c0abc945e6e260f301",
}


def technical(values: list[float], spy_move: float, row: dict) -> dict:
    if (len(values) != 50 or not all(isfinite(x) and x > 0 for x in values)
            or not isclose(values[-1], float(row["price"]), rel_tol=1e-10)):
        raise ValueError("inconsistent_watchlist_prices")
    current = values[-1]
    fast, slow = fmean(values[-20:]), fmean(values)
    move = (current/values[-21] - 1)*100
    levels = (values[-21], fast, slow)
    trend = "bullish" if current > max(levels) else "bearish" if current < min(levels) else "neutral"
    require(trend == row["trend"] and vote(move-spy_move, RELATIVE_THRESHOLD) == row["strength"],
            "technical_vote_mismatch")
    # Tomorrow's close exceeds the new SMA20 iff it exceeds the mean of today's last 19 closes.
    limits = values[-20], fmean(values[-19:]), fmean(values[-49:])
    return dict(move20=move, relative=move-spy_move, sma20=fast, sma50=slow,
                lower=min(limits), upper=max(limits), series=[round(x, 6) for x in values])


def financials(base: Path, item: dict, row: dict):
    path = base / "facts" / ("CIK"+item["cik"]+".json.gz")
    compressed = path.read_bytes()
    data = gzip.decompress(compressed)
    # The two original collectors seal the uncompressed response and the stored gzip respectively.
    source = data if base.name == "small" else compressed
    require(sha256(source).hexdigest() == item["factsSha"], "incorrect_filing_source")
    raw = parse_facts(data, item["cik"], THROUGH, AS_OF)
    available = date.fromisoformat(row["financialDate"])
    known = [r for r in raw if r.filedKnown and r.filed <= available and r.url and r.start and r.source == "sec"]
    known.sort(key=lambda r: (r.end, r.period == "annual", r.filed, r.reference), reverse=True)
    require(known and known[0].reference == row["accession"], "incorrect_latest_report")
    current = known[0]
    prior = comparable([r for r in known if r.url == current.url], current)
    pair = rolling_years(known, current, prior) if prior else None
    require(pair is not None, "missing_rolling_report")
    metrics, amounts = pair
    require(isclose(metrics.growthPct, float(row["growth"]), abs_tol=1e-8) and
            isclose(metrics.marginChangePp, float(row["margin"]), abs_tol=1e-8), "changed_operating_comparison")
    votes = [metrics.growthPct, metrics.marginChangePp, metrics.operatingChange]
    direction = "bullish" if sum(v > 0 for v in votes) >= 2 else "bearish" if sum(v < 0 for v in votes) >= 2 else "neutral"
    require(direction == row["operations"], "changed_operating_direction")
    terms = [*amounts.current.terms, *amounts.prior.terms]
    require(all(term.available <= available < THROUGH for term in terms), "premature_filing")
    return dict(end=str(current.end), revenue=amounts.current.revenue, priorRevenue=amounts.prior.revenue,
                profit=amounts.current.operating, priorProfit=amounts.prior.operating,
                refs=list(dict.fromkeys(t.reference.split()[-1] for t in terms)))


def company(row, item, tape, spy, benchmark, dates, sample, base):
    require(row["cik"] == item["cik"] and row["group"] == item["group"], "watchlist_identity")
    require(row["filed"] <= row["financialDate"] < row["signal"] == dates[-1], "unavailable_filing")
    require(all(d in tape for d in dates), "missing_watchlist_session")
    votes = [row[k] for k in VOTES]
    require(all(v in SIDES for v in votes) and consensus(*votes) == row["original"], "changed_consensus")
    numeric = {k: float(row[k]) for k in ("price", "growth", "margin", "multiple", "rank")}
    require(all(isfinite(v) for v in numeric.values()), "invalid_watchlist_fundamentals")
    technicals = technical([tape[d][1] for d in dates], benchmark, row)
    result = {
        "sample": sample, "name": item["name"], "fixed": row.get("fixed", row.get("candidate")),
        "yearly": row.get("yearly"), "ref": row["accession"].split()[-1],
        "holdingFiled": row.get("holdingFiled"), "holdingRef": row.get("holdingRef"),
        "cover": float(row["cover"]) if row["cover"] else None, "vol": estimate(row["signal"], tape, spy),
        **{k: row[k] for k in ("cik", "symbol", "group", "filed", "original", "settlement", *VOTES)},
        **numeric, **technicals, **financials(base, item, row),
    }
    return {k: round(v, 10) if isinstance(v, float) else v for k, v in result.items()}


def collect(root: Path, archive: Path, sample: str, spy, move, dates):
    primary = sample == "small"
    base = root / ("small" if primary else "external")
    folder = archive if primary else archive / "external"
    file = folder / ("results/waiting.csv.gz" if primary else "next/waiting.csv.gz")
    require(digest(file) == HASHES[sample], "changed_forward_sample")
    book = folder / ("ledger" if primary else "next")
    seal = json.loads((book/"seal.json").read_bytes())
    firms = book/"companies.json"
    require(digest(firms) == seal["companiesSha" if primary else "companies"], "changed_identity_list")
    names = {r["symbol"]: r for r in json.loads(firms.read_bytes())}
    source_log = archive/"input-changes.json"
    if not source_log.is_file():
        source_log = archive/"prepared/input-changes.json"
    changes = json.loads(source_log.read_bytes()) if primary else {}
    records = []
    for row in tables(file):
        symbol = row["symbol"]
        item = names[symbol]
        path = base/"market"/(symbol+".csv")
        sha = item["priceSha"]
        if symbol in changes:
            require(sha == changes[symbol]["trimmedSha"], "changed_preparation")
            sha = changes[symbol]["rawSha"]
        require(digest(path) == sha, "changed_price_history")
        records.append(company(row, item, prices(path), spy, move, dates, sample, base))
    for cohort in ("A", "B"):
        active = [r for r in records if r["group"] == cohort]
        counts = Counter(r["original"] for r in active)
        methods = ["fixed"] if primary else ["fixed", "yearly"]
        require(active and all(Counter(r[key] for r in active) == counts for key in methods), "unequal_forward_counts")
    return records


def build(root: Path, archive: Path, out: Path):
    spy = prices(root/"large/market/SPY.csv")
    seal = json.loads((archive/"ledger/seal.json").read_bytes())
    require(digest(root/"large/market/SPY.csv") == seal["spySha"], "changed_spy")
    dates = [str(d) for d in DAYS if d <= THROUGH][-50:]
    require(dates[-1] == str(THROUGH), "incorrect_snapshot")
    move = 100*(spy[dates[-1]][1] / spy[dates[-21]][1] - 1)
    items = [row for sample in HASHES for row in collect(root, archive, sample, spy, move, dates)]
    require(len(items) == len({x["cik"] for x in items}) == len({x["symbol"] for x in items}) == 328,
            "overlapping_samples")
    first = json.loads((archive/"web/summary.json").read_bytes())["forward"]
    later = json.loads((archive/"external/next/seal.json").read_bytes())
    require(all(first[k] == later[k] for k in ("entry", "exit")), "mismatched_forecast_windows")
    duration = (date.fromisoformat(first["exit"]) - date.fromisoformat(first["entry"])).days
    require(str(THROUGH) < first["entry"] and duration > 0, "incorrect_forecast_window")
    result = {"signal": dates[-1], "entry": first["entry"], "exit": first["exit"], "dates": dates,
              "costPct": .2+3*duration/365, "spyMove": move, "snapshots": HASHES,
              "spySeries": [round(spy[d][1], 6) for d in dates],
              "rows": sorted(items, key=lambda r: r["symbol"])}
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    save(out, "pending", result)
    print("Paired waiting records", len(items), dict(Counter(x["original"] for x in items)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("inputs", "archive", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    build(args.inputs, args.archive, args.output)
