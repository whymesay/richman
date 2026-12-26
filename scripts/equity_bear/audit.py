"""Second implementation using only the standard library, archived prices and filings.

No imports from the model, accounting or evaluation modules. Run *after* settlement.
"""

import argparse
import csv
import gzip
import json
import math
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from pathlib import Path
from statistics import fmean, pstdev

# Signed weights in units of 1/24 of the overall score.
WEIGHTS = {"cover": 6, "accrual": 2, "investment": 2, "profit": -2, "margin": -3,
           "yield": -3, "drift": -4, "reversal": 2}
TERMS = {"position": ["cover"], "quality": ["accrual", "investment", "profit"],
         "business": ["margin", "yield"], "path": ["drift", "reversal"]}
METHODS = ("original", "candidate")
SIDES = ("bearish", "bullish", "neutral")
D = date.fromisoformat


def require(test, message):
    if not test:
        raise ValueError(message)


def same(actual, expected, key):
    if expected is None:
        require(actual in ("", None), f"{key} should be empty")
    else:
        require(actual not in ("", None) and math.isclose(float(actual), expected, rel_tol=1e-9, abs_tol=1e-8),
                f"{key} mismatch {actual} vs {expected}")


def tables(path):
    reader = gzip.open if path.suffix == ".gz" else open
    with reader(path, "rt", newline="", encoding="utf-8-sig") as f:
        yield from csv.DictReader(f)


def facts(path, rows):
    data = json.loads(gzip.decompress(path.read_bytes()))
    require(str(data["cik"]).zfill(10) == rows[0]["cik"], "CIK mismatch")
    observed = defaultdict(set)
    records = set()
    tags = {"Assets": "assets", "NetIncomeLoss": "netIncome", "OperatingIncomeLoss": "operatingIncome",
            "NetCashProvidedByUsedInOperatingActivities": "operatingCash"}
    for tag, detail in data["facts"]["us-gaap"].items():
        if tag not in tags and not tag.startswith(("Revenue", "SalesRevenue")):
            continue
        for item in detail.get("units", {}).get("USD", []):
            pair = item["filed"], item["accn"]
            records.add(pair)
            if tag in tags:
                observed[pair, item["end"], tags[tag]].add(item["val"]/1e6)
    for row in rows:
        day = row["signal"]
        require(row["filed"] <= row["financialDate"] < day, "earnings release after signal")
        require((row["filed"], row["accession"].split()[-1]) in records, "unknown quarterly reference")
        for when in ("annual", "prior"):
            if not row[when+"Ref"]:
                continue
            pair = row[when+"Filed"], row[when+"Ref"].split()[-1]
            end = row[when+"End"]
            require(pair in records and end <= pair[0] < day, "unknown annual filing")
            if when == "annual":
                require((D(day) - D(end)).days <= 550, "stale financial statement")
                fields = tags.values()
            else:
                require(350 <= (D(row["annualEnd"]) - D(end)).days <= 380, "inconsistent annual periods")
                fields = ["priorAssets"]
            for key in fields:
                if row[key]:
                    values = observed[pair, end, "assets" if key == "priorAssets" else key]
                    require(float(row[key]) in values, f"SEC annual value {key}")
        if row["assets"] and float(row["assets"]) > 0:
            assets = float(row["assets"])
            ok = row["netIncome"] and row["operatingCash"]
            delta = (float(row["netIncome"]) - float(row["operatingCash"])) / assets if ok else None
            same(row["accrual"], delta, "accrual")
            same(row["profit"], float(row["operatingIncome"])/assets if row["operatingIncome"] else None, "profit")
            same(row["investment"], assets/float(row["priorAssets"])-1 if row["priorAssets"] else None, "investment")
        else:
            require(not any(row[k] for k in TERMS["quality"]), "quality without assets")
        same(row["yield"], 1/float(row["multiple"]), "earnings yield")


def finra(root, calendar, pool, records):
    parts = json.loads((root / "parts.json").read_bytes())
    partitions = sorted(x["partitions"][0] for x in parts["availablePartitions"])
    by_day = defaultdict(list)
    for r in records:
        by_day[r["signal"]].append(r)
    for day, rows in by_day.items():
        cutoff = calendar[calendar.index(day)-10]
        batch = max(t for t in partitions if t <= cutoff and 15 <= (D(day) - D(t)).days <= 40)
        names = defaultdict(list)
        for x in json.loads(gzip.decompress((root / "holdout" / (batch + ".json.gz")).read_bytes())):
            if x["marketClassCode"] != "OTC":
                names[x["symbolCode"]].append(x)
        for r in rows:
            require(r["settlement"] == batch, "different FINRA vintages in the same forecast")
            aliases = pool[r["cik"]]["aliases"]
            options = [i for s in aliases for i in names[s]]
            ratio = None
            if len(options) == 1:
                item = options[0]
                short, vol = item["currentShortPositionQuantity"], item["averageDailyVolumeQuantity"]
                if not item["stockSplitFlag"] and short is not None and short >= 0 and vol and vol > 0:
                    ratio = short/vol
                    require(r["borrowSymbol"] == item["symbolCode"] and item["settlementDate"] == batch,
                            "different FINRA symbol")
                    same(r["positionCount"], short, "short interest")
                    same(r["dailyVolume"], vol, "daily volume")
            same(r["cover"], ratio, "days to cover")


def prices(path):
    tape = {}
    for row in tables(path):
        day = row["Date"][:10]
        if day > "2026-12-24":
            continue
        require(day not in tape, "duplicate trading day")
        o, h, low, c, v, div = [float(row[k] or "nan") for k in ("Open", "High", "Low", "Close", "Volume", "Dividends")]
        if 1e-10 <= low <= min(o, c) <= max(o, c) <= h <= 1e10 and v > 0:
            tape[day] = o, c, div
    return tape


def price_features(row, stock, spy, history):
    if len(history) < 253 or not all(d in stock for d in history):
        require(not row["reversal"] and not row["drift"], "technical factor despite a missing quote")
        return
    momentum = [math.log(x[history[-1]][1]/x[history[-6]][1]) for x in (stock, spy)]
    same(row["reversal"], momentum[0] - momentum[1], "reversal")
    prior = history[:-21]
    a, m = [[math.log(x[b][1]/x[start][1]) for start, b in zip(prior, prior[1:])] for x in (stock, spy)]
    require(len(a) == 231, "momentum length")
    mean_m = fmean(m)
    ss = sum((z - mean_m)**2 for z in m)
    if ss > 1e-18:
        mean_s = fmean(a)
        beta = sum((s - mean_s) * (mkt - mean_m) for s, mkt in zip(a, m, strict=True))/ss
        same(row["beta"], beta, "beta")
        residuals = [s - beta*t for s, t in zip(a, m, strict=True)]
        scale = pstdev(residuals) * math.sqrt(231)
        same(row["drift"], sum(residuals)/scale if scale > 1e-10 else None, "residual momentum")


def ranking(rows):
    counts = Counter(r["original"] for r in rows)
    require(Counter(r["candidate"] for r in rows) == counts, "lost coverage")
    all_scores = {}
    inputs = {k: [float(r[k]) for r in rows if r[k]] for k in WEIGHTS}
    for r in rows:
        scores = {}
        for key, values in inputs.items():
            rank = 0
            if len(values) > 1 and r[key]:
                v = float(r[key])
                rank = (sum(t < v for t in values) - sum(t > v for t in values))/(len(values) - 1)
            same(r[key+"Rank"], rank, key+" rank")
            scores[key] = rank * WEIGHTS[key] / 24
        parts = {name: sum(scores[k] for k in terms) for name, terms in TERMS.items()}
        for name, effect in parts.items():
            same(r[name+"Contribution"], effect, name)
        same(r["score"], sum(parts.values()), "score")
        all_scores[r["cik"]] = parts
    for drop in ("", *TERMS):
        score = {k: round(sum(v for term, v in item.items() if term != drop), 12) for k, item in all_scores.items()}
        high = set(sorted(score, key=lambda k: (-score[k], k))[:counts["bearish"]])
        low = set(sorted(set(score) - high, key=lambda k: (score[k], k))[:counts["bullish"]])
        for row in rows:
            cik = row["cik"]
            expected = "bearish" if cik in high else "bullish" if cik in low else "neutral"
            require(row[drop+"Removed" if drop else "candidate"] == expected, f"rank allocation {row['symbol']} {drop}")


def movement(tape, window):
    entry = tape[window[0]][0]
    return (tape[window[-1]][1]/entry - 1)*100, 100*sum(tape[day][2] for day in window[1:])/entry


def pnl(rows, fees, borrow):
    first = rows[0]
    duration = (D(first["exit"]) - D(first["entry"])).days
    net = {k: float(first[k+"Move"]) + float(first[k+"DividendPct"]) - fees for k in ("ijr", "spy")}
    base = [float(r["move"]) + float(r["dividendPct"]) for r in rows]
    net["universe"] = fmean(base) - fees
    for k in METHODS:
        trades, long = [], []
        for r, total in zip(rows, base, strict=True):
            if r[k] == "neutral":
                continue
            long.append(total - fees)
            trades.append(total - fees if r[k] == "bullish" else -total - fees - duration*borrow/365)
        net[k] = fmean(trades or [0])
        if k == "candidate":
            net["candidateLong"] = fmean(long or [0])
    return net


def roi(values):
    return 100*(math.prod(1 + v/100 for v in values) - 1)


def portfolio(book, subset, holds, daily):
    grouped = defaultdict(list)
    for r in subset:
        grouped[r["signal"]].append(r)
    days = sorted(grouped)
    for key in METHODS:
        called = [r for r in subset if r[key] != "neutral"]
        shorts = [r for r in called if r[key] == "bearish"]
        hits = sum((1 if r[key] == "bullish" else -1)*float(r["move"]) > 0 for r in called)
        totals = book["summary"][key]
        require((len(called), hits, len(shorts), sum(float(r["move"]) < 0 for r in shorts)) ==
                tuple(totals[k] for k in ("calls", "hits", "bear", "bearHits")), "direction mismatch")
    for scenario, cost, borrow in [("base", .2, 3), ("zero", 0, 0), ("stress", .4, 6)]:
        series = {day: pnl(grouped[day], cost, borrow) for day in days}
        for side, recorded in book["costs"][scenario].items():
            if side in holds:
                actual = holds[side] - cost
            else:
                actual = roi([series[d][side] for d in days])
                if scenario == "base":
                    for y in book["years"]:
                        annual = roi([series[d][side] for d in days if d[:4] == str(y["year"])])
                        same(y["netPct"][side], annual, "annual " + side)
                    if daily is not None:
                        for d in days:
                            same(daily[d][side], series[d][side], "daily " + side)
            same(recorded, actual, scenario + " " + side)


def audit(root: Path):
    small = root / "small"
    result = root / "results"
    report = json.loads((result / "report.json").read_bytes())
    by_cik = defaultdict(list)
    sections = defaultdict(list)
    checked = {}
    files = {"ledgerSha": root / "ledger/predictions.csv.gz", "snapshotSha": result / "waiting.csv.gz",
             "outcomeSha": result / "outcomes.csv.gz"}
    for key, path in files.items():
        require(sha256(path.read_bytes()).hexdigest() == report[key], "invalid result digest")
    pool = {r["cik"]: r for r in json.loads((small / "pool.json").read_bytes())}
    prior = {r["cik"] for name in ("large", "mid") for r in json.loads((root/name/"pool.json").read_bytes())}
    require(len(pool) == 674 and not prior.intersection(pool), "cohort overlaps earlier companies")
    spy, ijr = prices(root / "large/market/SPY.csv"), prices(small / "market/IJR.csv")
    calendar = sorted(spy)
    start = calendar.index("2021-04-01")
    grid = calendar[start::20]
    require(len(grid) == 73 and grid[-1] == "2026-12-24", "grid changed")
    forecast_rows = list(tables(files["ledgerSha"]))
    outcomes = list(tables(files["outcomeSha"]))
    snapshots = list(tables(files["snapshotSha"]))
    for o in outcomes + snapshots:
        key = o["signal"], o["cik"]
        require(key not in checked, "duplicated outcome")
        checked[key] = o
    require(len(checked) == len(forecast_rows), "different number of settlement rows")
    for row in forecast_rows:
        cik, day = row["cik"], row["signal"]
        issuer = pool[cik]
        require(not {"move", "entry", "exit", "close", "status"}.intersection(row), "outcome in ledger")
        group = "AB"[sha256(("richman-fresh-"+cik).encode()).digest()[0]//128]
        require(group == row["group"] == issuer["group"] and row["symbol"] == issuer["symbol"], "wrong cohort")
        require(day in grid and any(a <= day and (not b or day < b) for a, b in issuer["membership"]), "membership")
        final = checked.pop((day, cik))
        for k, v in row.items():
            if final[k] != v:
                same(final[k], float(v), "changed forecast "+k)
        by_cik[cik].append(row)
        sections[day, group].append(row)
    require(not checked and len(sections) == 146, "missing groups")
    require(all(r["signal"] == grid[-1] and "move" not in r for r in snapshots), "unmatured forecast")
    for q in report["cover"]["quotas"]:
        panel = sections[q["day"], q["group"]]
        for k in METHODS:
            require([sum(r[k] == side for r in panel) for side in SIDES] == q[k], "quota report")
    for panel in sections.values():
        ranking(panel)
    finra(root / "si", calendar, pool, forecast_rows)
    index = {(r["signal"], r["cik"]): r for r in outcomes}
    gaps = []
    for cik, rows in by_cik.items():
        facts(small / "facts" / ("CIK" + cik + ".json.gz"), rows)
        symbol = pool[cik]["symbol"]
        stock = prices(small / "market" / (symbol + ".csv"))
        for row in rows:
            d = row["signal"]
            i = calendar.index(d)
            same(row["price"], stock[d][1], "signal price")
            price_features(row, stock, spy, calendar[i-252:i+1])
            if d == grid[-1]:
                continue
            outcome = index[d, cik]
            window = calendar[i+1:i+21]
            require(len(window) == 20 and (window[0], window[-1]) == (outcome["entry"], outcome["exit"]),
                    "window differs")
            holes = [t for t in window if t not in stock]
            if holes:
                require(outcome["status"] == "missing" and not outcome["move"], "imputed trade")
                gaps.append({"symbol": symbol, "signal": d, "dates": holes})
            else:
                require(outcome["status"] == "complete", "unjustified exclusion")
                same(outcome["open"], stock[window[0]][0], "entry price")
                same(outcome["close"], stock[window[-1]][1], "exit price")
            for key, tape in [("", stock), ("spy", spy), ("ijr", ijr)]:
                if holes and not key:
                    continue
                move, div = movement(tape, window)
                same(outcome[key+"Move" if key else "move"], move, "price change")
                same(outcome[key+"DividendPct" if key else "dividendPct"], div, "cash dividends")
    missing = {x["signal"] for x in gaps}
    require(report["gapDates"] == sorted(missing) and len(gaps) == report["cover"]["missing"], "missing mismatch")
    for k in METHODS:
        for part, side in (("all", None), ("bear", "bearish"), ("bull", "bullish")):
            subset = [r for r in outcomes if (r[k] == side if side else r[k] != "neutral")]
            stats = report["bounds"][k][part]
            unknown = sum(r["move"] == "" for r in subset)
            hits = sum(1 for r in subset if r["move"] and float(r["move"]) * (1 if r[k] == "bullish" else -1) > 0)
            require((stats["n"], stats["hits"], stats["unknown"]) == (len(subset), hits, unknown), "bounds")
            same(stats["low"], 100*hits/len(subset), "min precision")
            same(stats["high"], 100*(hits+unknown)/len(subset), "max precision")
    completed = [r for r in outcomes if r["signal"] not in missing]
    if "overall" in report:
        hold = {name: sum(movement(data, calendar[start+1:])) for name, data in (("spyHold", spy), ("ijrHold", ijr))}
        daily = {r["signal"]: r for r in tables(result / "daily.csv")}
        require(len(daily) == 72 - len(missing), "omitted day")
        portfolio(report["overall"], completed, hold, daily)
        for g in "AB":
            portfolio(report["groups"][g], [r for r in completed if r["group"] == g], hold, None)
    require(not gaps or not report["passed"], "false promotion")
    return {"forecasts": len(forecast_rows), "settlements": len(outcomes), "awaiting": len(snapshots),
            "completeDates": 72 - len(missing), "cohortDates": len(sections)-2, "gaps": gaps, "matched": True}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    result = audit(args.root)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    print("Verified", result["forecasts"], "forecasts and", result["completeDates"], "fully priced dates.")
