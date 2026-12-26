"""Independent read-only verification of the sealed N-PORT replication, using the standard library.

The model, calendar, position reader, accounting, and evaluation code are deliberately not imported.
The fit is verified via the penalized normal equations, whose solution is unique for positive ridge.
"""

import argparse
import gzip
import json
import math
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import fmean, pstdev
from xml.etree import ElementTree

from scripts.equity_bear.audit import (
    SIDES,
    WEIGHTS,
    D,
    facts,
    movement,
    price_features,
    prices,
    require,
    roi,
    same,
    tables,
)

EXTRA = ("idio63", "max21", "reaction", "positionChange")
FEATURES = (*WEIGHTS, "vote", *EXTRA)
METHODS = ("original", "fixed", "yearly")
FUNDS = ("spy", "ijr", "iwm")


def read(path):
    return json.loads(path.read_bytes())


def verify(path, expected):
    require(sha256(path.read_bytes()).hexdigest() == expected, f"changed file {path.name}")


def centered(values):
    """Difference of counts below and above; missing values neither win nor lose."""
    observed = sorted(float(v) for v in values if v != "")
    n = len(observed)
    return [(bisect_left(observed, float(x)) + bisect_right(observed, float(x)) - n)/(n-1)
            if x != "" and n > 1 else 0. for x in values]


def vectors(rows):
    return list(zip(*(centered([r[k] for r in rows]) for k in FEATURES), strict=True))


def equations(rows):
    data = [(r, x) for r, x in zip(rows, vectors(rows), strict=True) if r["move"]]
    labels = [float(r["move"]) for r, _ in data]
    if not data:
        return []
    targets = [((y < 0) - (y > 0) - rank) / 2 for y, rank in zip(labels, centered(labels), strict=True)]
    avg = fmean(targets)
    return [(x, t - avg) for (_, x), t in zip(data, targets, strict=True)]


def annual_fit(archive, calendar, forbidden):
    train, models = archive / "train.csv.gz", read(archive / "models.json")
    seal = read(archive / "seal.json")
    for file, key in (("train.csv.gz", "rows"), ("models.json", "models"), ("companies.json", "companies")):
        verify(archive / file, seal[key])
    firms = {x["cik"]: x for x in read(archive / "companies.json")}
    require(len(firms) == 468 and not set(firms) & forbidden, "training/test issuer overlap")
    require(all(sha256(c.encode()).digest()[0] % 4 != 0 for c in firms), "reserved firm in fit")
    data = list(tables(train))
    dates = defaultdict(list)
    for r in data:
        d, cik = r["signal"], r["cik"]
        i = calendar.index(d)
        require(r["group"] == "Dev" and firms[cik]["symbol"] == r["symbol"], "wrong prior company")
        require(r["entry"] == calendar[i+1] and r["exit"] == calendar[i+20], "training horizon")
        require(r["filed"] <= r["financialDate"] < d and r["afterReport"] <= d, "future information")
        dates[d].append(r)
    start = calendar.index("2018-02-20")
    expected = [calendar[i] for i in range(start, len(calendar)-20, 20) if calendar[i+20] < "2026-01-01"]
    require(sorted(dates) == expected and len(set((r["cik"], r["signal"]) for r in data)) == len(data),
            "training grid changed")
    inputs = {rows[0]["exit"]: equations(rows) for rows in dates.values()}
    require(sorted(models) == [str(i) for i in range(2020, 2027)], "wrong annual schedule")
    errors = []
    for key, model in models.items():
        cutoff = key+"-01-01"
        batches = [batch for d, batch in inputs.items() if d < cutoff and batch]
        before = [r for r in data if r["exit"] < cutoff]
        known = [r for r in before if r["move"]]
        require(model["end"] == max(r["exit"] for r in known) < cutoff
                and model["start"] == min(r["signal"] for r in known)
                and (model["n"], model["unknown"]) == (len(known), len(before)-len(known))
                and model["dates"] == len(batches) and model["issuers"] == len({r["cik"] for r in known}),
                "incorrect fit sample")
        weights = [model["weights"][k] for k in FEATURES]
        # Gradient / 2. Compute the mean error within each date before weighting dates equally.
        sums = [w/3 for w in weights]
        for batch in batches:
            for x, y in batch:
                error = (math.sumprod(x, weights)-y) / (len(batches)*len(batch))
                for k, val in enumerate(x):
                    sums[k] += val*error
        errors.append(max(map(abs, sums)))
    require(max(errors) < 2e-11, f"annual weights violate ridge equations {max(errors)}")
    return models, firms, data, max(errors)


def positions(folder, calendar, firms, rows):
    files = read(folder.parent / "parts.json")["availablePartitions"]
    dates = sorted(x["partitions"][0] for x in files)
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["signal"]].append(r)
    for d, group in by_day.items():
        limit = calendar[calendar.index(d)-10]
        batch = max(t for t in dates if t <= limit and 15 <= (D(d)-D(t)).days <= 40)
        previous = dates[dates.index(batch)-2]
        for day, target in ((batch, "cover"), (previous, "earlierCover")):
            records = defaultdict(list)
            for item in json.loads(gzip.decompress((folder / (day+".json.gz")).read_bytes())):
                require(item["settlementDate"] == day, "FINRA date")
                if item["marketClassCode"] != "OTC":
                    records[item["symbolCode"]].append(item)
            for r in group:
                require((r["settlement"], r["earlierBatch"]) == (batch, previous), "short position lookahead")
                options = [item for name in firms[r["cik"]].get("aliases", [r["symbol"]]) for item in records[name]]
                value = None
                if len(options) == 1:
                    item = options[0]
                    vol, qty = item["averageDailyVolumeQuantity"], item["currentShortPositionQuantity"]
                    if not item["stockSplitFlag"] and vol and vol > 0 and qty is not None and qty >= 0:
                        value = qty/vol
                        if target == "cover":
                            require(r["borrowSymbol"] == item["symbolCode"], "borrow identity")
                            same(r["positionCount"], qty, "quantity")
                            same(r["dailyVolume"], vol, "volume")
                same(r[target], value, target)


def market_features(r, calendar, stock, spy, actions):
    i = calendar.index(r["signal"])
    price_features(r, stock, spy, calendar[i-252:i+1])
    before = calendar[bisect_left(calendar, r["filed"])-1]
    after = calendar[bisect_right(calendar, r["filed"])]
    require(r["beforeReport"] == before and r["afterReport"] == after <= r["signal"], "filing reaction dates")
    reaction = None
    if before in stock and after in stock:
        reaction = math.log((spy[after][1]*stock[before][1])/(spy[before][1]*stock[after][1]))
    same(r["reaction"], reaction, "filing price reaction")
    delta = None
    if r["cover"] and r["earlierCover"] and not any(r["earlierBatch"] < d <= r["settlement"] for d in actions):
        delta = math.log((1+float(r["cover"]))/(1+float(r["earlierCover"])))
    same(r["positionChange"], delta, "change in days to cover")
    require(int(r["vote"]) == {"bullish": -1, "neutral": 0, "bearish": 1}[r["original"]], "vote direction")
    maximum = volatility = None
    window = calendar[i-63:i+1]
    if all(d in stock for d in window[-22:]):
        maximum = max(math.log(stock[b][1]/stock[a][1]) for a, b in zip(window[-22:-1], window[-21:], strict=True))
    if all(d in stock for d in window):
        s, m = [[math.log(line[b][1]/line[a][1]) for a, b in zip(window, window[1:])] for line in (stock, spy)]
        av, center = fmean(s), fmean(m)
        squares = sum((v-center)**2 for v in m)
        if squares > 1e-18:
            coef = sum((a-av)*(b-center) for a, b in zip(s, m, strict=True))/squares
            volatility = pstdev(a - coef*b for a, b in zip(s, m, strict=True))
    same(r["max21"], maximum, "maximum daily jump")
    same(r["idio63"], volatility, "residual volatility")


def prior_audit(root, calendar, spy, forbidden):
    x = root / "external"
    models, firms, rows, maximum = annual_fit(x / "train", calendar, forbidden)
    positions(x / "interest/train", calendar, firms, rows)
    verify(root / "large/market/SPY.csv", read(x / "train/seal.json")["spy"])
    by_cik = defaultdict(list)
    for r in rows:
        by_cik[r["cik"]].append(r)
    for cik, group in by_cik.items():
        item = firms[cik]
        path = root / "large/market" / (item["symbol"]+".csv")
        statements = root / "large/facts" / ("CIK"+cik+".json.gz")
        verify(path, item["priceSha"])
        # Historical development manifest fingerprints the uncompressed SEC response.
        require(sha256(gzip.decompress(statements.read_bytes())).hexdigest() == item["factsSha"], "prior SEC content")
        facts(statements, group)
        stock = prices(path)
        actions = {r["Date"][:10] for r in tables(path) if float(r["Stock Splits"])}
        for r in group:
            market_features(r, calendar, stock, spy, actions)
            i = calendar.index(r["signal"])
            window = calendar[i+1:i+21]
            result = movement(stock, window)[0] if all(d in stock for d in window) else None
            same(r["move"], result, "training movement")
    return models, {"rows": len(rows), "companies": len(by_cik), "fits": len(models),
                    "unknown": sum(not r["move"] for r in rows), "maxEquationError": maximum}


def nport(x, calendar):
    allowed = {(r["accession"], r["isin"]): r for r in tables(x / "pool/identities.csv") if r["status"] == "included"}
    records = {}
    reports = [h["_source"] for h in read(x / "sources/search.json")["hits"]["hits"] if h["_source"]["form"] == "NPORT-P"]
    for source in reports:
        end, filed, ref = source["period_ending"], source["file_date"], source["adsh"]
        root = ElementTree.fromstring(gzip.decompress((x / "sources" / (end+".xml.gz")).read_bytes()))
        require(root.findtext(".//{*}seriesId") == "S000004344" and root.findtext(".//{*}repPdDate") == end <= filed,
                "wrong N-PORT series")
        session = calendar[bisect_right(calendar, end)-1]
        for item in root.findall(".//{*}invstOrSec"):
            tag = item.find("{*}identifiers/{*}isin")
            if tag is None:
                continue
            isin = tag.get("value")
            row = allowed.get((ref, isin))
            if not row:
                continue
            fields = ("assetCat", "payoffProfile", "curCd", "invCountry", "units", "isRestrictedSec")
            if [item.findtext("{*}" + k) for k in fields] != ["EC", "Long", "USD", "US", "NS", "N"]:
                continue
            require(row["holding"] == item.findtext("{*}name") and row["filed"] == filed, "wrong holding")
            shares, value = float(item.findtext("{*}balance")), float(item.findtext("{*}valUSD"))
            key = filed, row["cik"]
            require(key not in records, "fund holding duplicated")
            records[key] = (ref, isin, end, session, value/shares if shares else None)
    require(len(reports) == 29 and len(allowed) == len(records), "incomplete N-PORT extraction")
    return sorted(r["file_date"] for r in reports), records


def check_holdings(row, releases, positions, stock, actions):
    d = row["signal"]
    latest = releases[bisect_left(releases, d)-1]
    ref, isin, end, session, implied = positions[latest, row["cik"]]
    require((latest, ref, isin, end, session) == tuple(row[k] for k in
            ("holdingFiled", "holdingRef", "isin", "holdingEnd", "holdingSession")), "premature or stale filing")
    same(row["holdingPrice"], implied, "N-PORT price")
    actual = stock[session][1] * math.prod(v for day, v in actions.items() if day > session)
    same(row["anchorPrice"], actual, "reconstructed unit price")
    diff = 100*(actual/implied-1)
    require(abs(diff) <= 2+1e-9, "release price mismatch")
    same(row["anchorDifferencePct"], diff, "anchor difference")


def check_rankings(rows, model):
    require(model["end"] < rows[0]["signal"][:4]+"-01-01", "future coefficients")
    scores = defaultdict(dict)
    counts = Counter(r["original"] for r in rows)
    require(not set(counts).difference(SIDES), "wrong direction")
    for r, x in zip(rows, vectors(rows), strict=True):
        cid = r["cik"]
        fixed = math.fsum(v*WEIGHTS[k]/24 for k, v in zip(FEATURES, x, strict=True) if k in WEIGHTS)
        effects = {k: v * model["weights"][k] for k, v in zip(FEATURES, x, strict=True)}
        score = math.fsum(effects.values())
        same(r["fixedScore"], fixed, "fixed score")
        same(r["yearlyScore"], score, "annual score")
        scores["fixed"][cid], scores["yearly"][cid] = round(fixed, 12), round(score, 12)
        for k, v in zip(FEATURES, x, strict=True):
            same(r[k+"Contribution"], effects[k], k+" contribution")
            if k in EXTRA:
                same(r[k+"Rank"], v, k+" rank")
                scores[k+"Removed"][cid] = round(score-effects[k], 12)
    for name, values in scores.items():
        high = set(sorted(values, key=lambda k: (-values[k], k))[:counts["bearish"]])
        low = set(sorted(values.keys()-high, key=lambda k: (values[k], k))[:counts["bullish"]])
        for r in rows:
            side = "bearish" if r["cik"] in high else "bullish" if r["cik"] in low else "neutral"
            require(r[name] == side, "rank changed "+name)
        require(counts == Counter(r[name] for r in rows), "lost coverage")


def check_outcome(row, outcome, calendar, stock, funds):
    i = calendar.index(row["signal"])
    window = calendar[i+1:i+21]
    require((window[0], window[-1], outcome["horizon"]) == (outcome["entry"], outcome["exit"], "20"),
            "invalid holding period")
    for key, tape in funds.items():
        move, div = movement(tape, window)
        same(outcome[key+"Move"], move, "ETF price change")
        same(outcome[key+"DividendPct"], div, "ETF distributions")
    holes = [t for t in window if t not in stock]
    if holes:
        require(outcome["status"] == "missing" and not any(outcome[k] for k in ("move", "open", "close", "dividendPct"))
                and outcome["missingDays"] == " ".join(holes), "outcome incorrectly filled")
        return True
    require(outcome["status"] == "complete" and not outcome["missingDays"], "unjustified missing mark")
    same(outcome["open"], stock[window[0]][0], "opening price")
    same(outcome["close"], stock[window[-1]][1], "closing price")
    move, div = movement(stock, window)
    same(outcome["move"], move, "stock price change")
    same(outcome["dividendPct"], div, "stock distributions")
    return False


def check_side(report, rows):
    for name in METHODS:
        for tag, side in [("all", None), ("bear", "bearish"), ("bull", "bullish")]:
            calls = [r for r in rows if (r[name] == side if side else r[name] != "neutral")]
            unknown = sum(not r["move"] for r in calls)
            hits = sum(1 for r in calls if r["move"] and (1 if r[name] == "bullish" else -1)*float(r["move"]) > 0)
            value = report["bounds"][name][tag]
            require((len(calls), unknown, hits) == (value["n"], value["unknown"], value["hits"]), "bounds counts")
            same(value["low"], hits*100/len(calls), "lower bound")
            same(value["high"], (hits+unknown)*100/len(calls), "upper bound")


def net(rows, fee, borrow):
    first = rows[0]
    carry = borrow*(D(first["exit"])-D(first["entry"])).days/365
    result = {k: float(first[k+"Move"])+float(first[k+"DividendPct"])-fee for k in FUNDS}
    total = [float(r["move"]) + float(r["dividendPct"]) for r in rows]
    result["universe"] = fmean(total)-fee
    for name in METHODS:
        active = [(r[name], v) for r, v in zip(rows, total, strict=True) if r[name] != "neutral"]
        result[name] = fmean([v-fee if s == "bullish" else -v-fee-carry for s, v in active] or [0])
        result[name+"Long"] = fmean([v-fee for _, v in active] or [0])
    return result


def summary(report, rows):
    declines = sum(float(r["move"]) < 0 for r in rows)
    require(report["eligible"] == len(rows) and report["down"] == declines, "wrong summary population")
    for name in METHODS:
        b = [r for r in rows if r[name] == "bearish"]
        a = [r for r in rows if r[name] == "bullish"]
        wins = sum(float(r["move"]) < 0 for r in b)
        gains = sum(float(r["move"]) > 0 for r in a)
        stats = report[name]
        require((stats["bear"], stats["bearHits"], stats["bull"], stats["bullHits"], stats["bearIssuers"]) ==
                (len(b), wins, len(a), gains, len(set(r["cik"] for r in b))), "direction counts")
        same(stats["bearRecallPct"], 100*wins/declines if declines else None, "recall")
        same(stats["accuracyPct"], 100*(wins+gains)/(len(a)+len(b)) if b or a else None, "accuracy")
    periods = defaultdict(list)
    for row in rows:
        periods[row["signal"]].append(row)
    days = [net(periods[k], .2, 3.) for k in sorted(periods)]
    for name, amount in report["capital"].items():
        same(amount, roi(d[name] for d in days), "period capital "+name)


def books(report, rows, daily, holds):
    summary(report["all"], rows)
    for name in "AB":
        summary(report["groups"][name], [r for r in rows if r["group"] == name])
    for year in report["years"]:
        summary(year, [r for r in rows if r["signal"][:4] == str(year["year"])])
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["signal"]].append(r)
    require(by_day.keys() == daily.keys(), "missing complete days")
    for setting, fee, rate in [("base", .2, 3.), ("zero", 0., 0.), ("stress", .4, 6.)]:
        all_days = {d: net(by_day[d], fee, rate) for d in sorted(by_day)}
        for name, amount in report["costs"][setting].items():
            value = holds[name]-fee if name in holds else roi(p[name] for p in all_days.values())
            same(amount, value, f"{name} {setting}")
            if setting == "base" and name not in holds:
                peak = nav = 1
                worst = 0
                for day, line in all_days.items():
                    same(daily[day][name], line[name], name+" 20-day return")
                    nav *= 1+line[name]/100
                    peak = max(peak, nav)
                    worst = min(worst, nav/peak-1)
                same(report["drawdowns"][name], 100*worst, "drawdown")


def audit(root):
    x = root / "external"
    output, ledger = x / "results", x / "ledger"
    report, seal = read(output / "report.json"), read(ledger / "seal.json")
    funds = {"spy": prices(root / "large/market/SPY.csv"), "ijr": prices(root / "small/market/IJR.csv"),
             "iwm": prices(x / "market/IWM.csv")}
    calendar = sorted(funds["spy"])
    start = calendar.index("2020-01-02")
    grid = calendar[start:-20:20]
    require(len(grid) == 87 and grid[-1] == "2026-11-05" and grid == seal["grid"], "wrong test calendar")
    old = {r["cik"] for name in ("large", "mid", "small") for r in read(root / name / "pool.json")}
    pool = {r["cik"]: r for r in read(x / "pool/pool.json")}
    require(len(pool) == 1301 and not set(pool).intersection(old), "not issuer-disjoint")
    require(not report["promoted"] and seal["ledger"] == report["ledgerSha"], "promotion or prediction mismatch")
    verify(ledger / "predictions.csv.gz", seal["ledger"])
    verify(output / "outcomes.csv.gz", report["outcomeSha"])
    verify(x / "train/seal.json", seal["modelSha"])
    verify(x / "pool/pool.json", seal["roster"])
    models, history = prior_audit(root, calendar, funds["spy"], set(pool))
    rows = list(tables(ledger / "predictions.csv.gz"))
    results = list(tables(output / "outcomes.csv.gz"))
    lookup = {(r["signal"], r["cik"]): r for r in results}
    require(len(lookup) == len(results) == len(rows) == report["cover"]["eligible"], "missing outcome")
    branches = defaultdict(list)
    by_cik = defaultdict(list)
    releases, records = nport(x, calendar)
    for r in rows:
        require(not set(r).intersection({"entry", "exit", "move", "status", "close", "open", "dividendPct",
                                        "spyMove", "ijrMove", "iwmMove"}), "outcome in forecast")
        d, cik = r["signal"], r["cik"]
        firm = pool[cik]
        require(d in grid and firm["symbol"] == r["symbol"] and any(a <= d and (not b or b > d)
                for a, b in firm["membership"]), "membership mismatch")
        bucket = "AB"[sha256(("richman-fresh-"+cik).encode()).digest()[0]//128]
        require(firm["group"] == r["group"] == bucket, "incorrect partition")
        result = lookup[d, cik]
        for k, value in r.items():
            if value != result[k]:
                same(result[k], float(value), "changed forecast "+k)
        branches[d, bucket].append(r)
        by_cik[cik].append(r)
    require(len(branches) == 174 and len(set((r["signal"], r["cik"]) for r in rows)) == len(rows), "cohort grid")
    for q in report["cover"]["quotas"]:
        batch = branches[q["day"], q["group"]]
        for name in METHODS:
            require(q[name] == [sum(r[name] == s for r in batch) for s in SIDES], "coverage table")
    for (day, _), batch in branches.items():
        check_rankings(batch, models[day[:4]])
    positions(x / "interest/test", calendar, pool, rows)
    gaps = []
    for cik, group in by_cik.items():
        facts(x / "facts" / ("CIK"+cik+".json.gz"), group)
        path = x / "market" / (pool[cik]["symbol"]+".csv")
        stock = prices(path)
        actions = {r["Date"][:10]: float(r["Stock Splits"]) for r in tables(path)
                   if float(r["Stock Splits"]) and r["Date"][:10] <= calendar[-1]}
        for row in group:
            d = row["signal"]
            same(row["price"], stock[d][1], "signal close")
            market_features(row, calendar, stock, funds["spy"], actions)
            check_holdings(row, releases, records, stock, actions)
            if check_outcome(row, lookup[d, cik], calendar, stock, funds):
                gaps.append((d, cik))
    missing = {day for day, _ in gaps}
    require(sorted(missing) == report["gapDates"] and len(gaps) == report["cover"]["missing"]
            and bool(gaps) == report["diagnosticOnly"], "gap report")
    check_side(report, results)
    if "all" in report:
        full = calendar[start+1:calendar.index(grid[-1])+21]
        holds = {k+"Hold": sum(movement(v, full)) for k, v in funds.items()}
        books(report, [r for r in results if r["signal"] not in missing],
              {r["signal"]: r for r in tables(output / "daily.csv")}, holds)
        if missing:
            require(all(not g["passed"] for g in report["gates"].values()), "false promotion")
    notice = read(x / "next/seal.json")
    verify(x / "next/waiting.csv.gz", notice["snapshotSha"])
    verify(x / "train/models.json", notice["models"])
    forward = list(tables(x / "next/waiting.csv.gz"))
    require(len(forward) == len(set(r["cik"] for r in forward)) == notice["n"], "forward company count")
    positions(x / "interest/next", calendar, pool, forward)
    for branch in "AB":
        check_rankings([r for r in forward if r["group"] == branch], models["2026"])
    for r in forward:
        require(r["signal"] == calendar[-1] and not {"move", "entry", "exit", "status"}.intersection(r)
                and r["group"] == pool[r["cik"]]["group"] and r["symbol"] == pool[r["cik"]]["symbol"],
                "unresolved snapshot")
        file = x/"market"/(r["symbol"]+".csv")
        tape = prices(file)
        same(r["price"], tape[calendar[-1]][1], "unresolved anchor")
        actions = {v["Date"][:10]: float(v["Stock Splits"]) for v in tables(file) if float(v["Stock Splits"])}
        check_holdings(r, releases, records, tape, actions)
        market_features(r, calendar, tape, funds["spy"], actions)
        facts(x/"facts"/("CIK"+r["cik"]+".json.gz"), [r])
    return {"training": history, "holdings": len(records), "releases": len(releases), "issuers": len(by_cik),
            "awaiting": len(forward),
            "forecasts": len(rows), "cohortDates": len(branches), "completeDates": len(grid)-len(missing),
            "matched": True, "gaps": sorted(gaps)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    verified = audit(args.root)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(verified, f, indent=2)
        f.write("\n")
    print("Verified", verified["forecasts"], "forecasts and", verified["completeDates"], "fully priced dates.")
