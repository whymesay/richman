"""Render a local, post-test cost sensitivity report from sealed result files using the standard library."""

import argparse
import csv
import gzip
import json
from collections import defaultdict
from datetime import date
from hashlib import sha256
from math import isclose, isfinite, prod
from pathlib import Path
from statistics import fmean

SIDES = {"bullish": 1, "neutral": 0, "bearish": -1}
BASE_FEE_BP = 10  # One leg
BASE_BORROW = 3  # Percentage per year
BOOKS = ("original", "candidate", "matched", "pool", "spy")


def compound(changes: list[float]) -> float:
    if not changes or any(not isfinite(value) or value <= -100 for value in changes):
        raise ValueError("invalid_wealth_path")
    return (prod(1 + value / 100 for value in changes) - 1) * 100


def read_days(path: Path) -> dict[str, list[dict]]:
    groups = defaultdict(list)
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for item in csv.DictReader(stream):
            if item["exit"] and float(item["horizon"]) == 20:
                groups[item["signal"]].append(item)
    return dict(sorted(groups.items()))


def decompose(day: str, rows: list[dict], model: str) -> dict:
    """Store unadjusted daily returns, not a single net series rescaled by a guessed turnover."""
    dates = {(r["entry"], r["exit"]) for r in rows}
    if len(dates) != 1 or len(set(r["cik"] for r in rows)) != len(rows):
        raise ValueError("unaligned_trade_date")
    entry, exit_day = dates.pop()
    if not day < entry < exit_day or any(r["signal"] != day for r in rows):
        raise ValueError("invalid_dates")
    held = (date.fromisoformat(exit_day) - date.fromisoformat(entry)).days
    total = [float(x["move"]) + float(x["dividendPct"]) for x in rows]
    benchmark = {float(x["spyMove"]) + float(x["spyDividendPct"]) for x in rows}
    if len(benchmark) != 1:
        raise ValueError("unaligned_spy")
    books = {"pool": [fmean(total), len(rows), 0], "spy": [benchmark.pop(), 1, 0]}
    for name, key in (("original", "original"), ("candidate", model)):
        active = [(SIDES[r[key]], gross) for r, gross in zip(rows, total, strict=True) if r[key] != "neutral"]
        n = len(active)
        shorts = sum(side < 0 for side, _ in active)
        gross = fmean(side * value for side, value in active) if active else 0
        books[name] = [gross, n, shorts]
        if name == "candidate":
            books["matched"] = [fmean(v for _, v in active) if n else 0, n, 0]
    return {"day": day, "entry": entry, "end": exit_day, "held": held, "books": books}


def net_change(period: dict, key: str, fee_bp: float, borrow: float) -> float:
    gross, n, shorts = period["books"][key]
    return gross - 2 * fee_bp / 100 - borrow * period["held"] / 365 * shorts / n if n else 0


def make_view(path: Path, report: dict, model: str) -> dict:
    groups = read_days(path)
    periods = [decompose(d, r, model) for d, r in groups.items()]
    p = report["portfolio"]
    if (not periods or len(periods) != report["full"]["days"]
            or sum(map(len, groups.values())) != report["full"]["eligible"]
            or periods[0]["entry"] != p["first"] or periods[-1]["end"] != p["last"]
            or any(b["day"] < a["end"] for a, b in zip(periods, periods[1:]))):
        raise ValueError("inconsistent_coverage")
    for book in BOOKS:
        key = {"matched": "candidateLong", "pool": "universe"}.get(book, book)
        after = compound([net_change(d, book, BASE_FEE_BP, BASE_BORROW) for d in periods])
        if not isclose(after, p[key]["netPct"], abs_tol=1e-8):
            raise ValueError("portfolio_does_not_reconcile")
    summary = report["full"]["candidate"]
    counts = [d["books"]["candidate"][1] for d in periods]
    shorts = [d["books"]["candidate"][2] for d in periods]
    if (sum(counts) != summary["calls"] or sum(shorts) != summary["bear"]
            or sum(n > 0 for n in shorts) != summary["bearDays"]):
        raise ValueError("inconsistent_signals")
    return {"days": periods, "spyHoldGross": p["buyHoldPct"] + BASE_FEE_BP * 2 / 100,
            "issuers": report["full"]["issuers"], "windows": report["full"]["eligible"],
            "bear": summary["bear"], "bearHits": summary["bearHits"], "bearDays": summary["bearDays"],
            "bearRecall": summary["bearRecallPct"], "accuracy": summary["accuracyPct"],
            "matchedLong": summary["matchedLongPct"], "idle": counts.count(0), "one": counts.count(1)}


def render(root: Path, destination: Path) -> None:
    def source(name):
        return json.loads((root / name).read_bytes())

    primary = source("evaluation/report.json")
    extra = source("transfer/transfer.json")
    quality = source("quality/score-quality.json")
    if (primary["modelSha"] != extra["modelSha"] or primary["passed"] or extra["passed"]
            or primary["modelSha"] != quality["modelSha"]
            or sha256((root / "frozen/model.json").read_bytes()).hexdigest() != primary["modelSha"]
            or primary["costs"]["roundTripPct"] != BASE_FEE_BP * 2 / 100
            or primary["costs"]["borrowYearPct"] != BASE_BORROW):
        raise ValueError("wrong_report_version")
    views = {
        "large": make_view(root / "evaluation/windows.csv.gz", primary, "candidate"),
        "medium": make_view(root / "transfer/predictions.csv.gz", extra["fixed"], "fixed"),
        "ranked": make_view(root / "transfer/predictions.csv.gz", extra["ranked"], "ranked"),
    }
    common = [(t["day"], t["entry"], t["end"], t["books"]["spy"]) for t in views["large"]["days"]]
    if len(common) != 62 or any(
        [(t["day"], t["entry"], t["end"], t["books"]["spy"]) for t in v["days"]] != common
        for v in views.values()
    ):
        raise ValueError("unexpected_dates")
    for group, ref in (("large", primary["full"]), ("unseen", primary["unseen"]), ("medium", extra["fixed"]["full"])):
        item = quality[group]
        if (item["windows"] != ref["eligible"] or item["dates"] != ref["days"]
                or item["defined"] != item["dates"] or item["draws"]["auc"] != 5000):
            raise ValueError("inconsistent_score_quality")
    template = Path(__file__).with_name("cost_report.html").read_text(encoding="utf-8")
    if template.count("__SEALED_RETURNS__") != 1:
        raise ValueError("invalid_template")
    data = json.dumps({**views, "quality": quality}, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    page = template.replace("__SEALED_RETURNS__", data)
    destination.mkdir(exist_ok=False, parents=True, mode=0o700)
    (destination / "equity-review.html").write_text(page, encoding="utf-8")
    with (destination / "cost-scenarios.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["样本", "单边交易费基点", "年化借券费%", "原规则%", "冻结或同次数%", "对应全多%",
                         "合格池等权%", "SPY同窗%", "SPY连续持有%", "无方向期数", "仅持一股期数",
                         "看空占有方向判断%", "平均空头仓位%", "全空头期数", "最少持股数"])
        for name, key in (("大盘股", "large"), ("中盘股", "medium"), ("中盘股排序诊断", "ranked")):
            v = views[key]
            counts = [d["books"]["candidate"][1] for d in v["days"]]
            shorts = [d["books"]["candidate"][2] for d in v["days"]]
            weights = [s / n if n else 0 for s, n in zip(shorts, counts, strict=True)]
            for fee, borrow in ((0, 0), (10, 0), (10, 3), (20, 6)):
                gains = [compound([net_change(d, k, fee, borrow) for d in v["days"]]) for k in BOOKS]
                writer.writerow([name, fee, borrow, *[round(n, 6) for n in gains],
                                 round(v["spyHoldGross"] - .02 * fee, 6), v["idle"], v["one"],
                                 round(sum(shorts) / sum(counts) * 100, 6), round(fmean(weights) * 100, 6),
                                 weights.count(1), min(counts)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Extracted local equity-validation package")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    render(args.archive, args.output)


if __name__ == "__main__":
    main()
