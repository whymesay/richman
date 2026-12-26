"""Retrospective risk accounting only. These observations are not available at forecast time."""

import gzip
import json
from collections import defaultdict
from datetime import date
from math import isclose
from pathlib import Path
from statistics import fmean

from .audit import tables


def reports(path):
    # Count unamended domestic annual and quarterly filing dates. A release may precede the filing.
    days = {}
    data = json.loads(gzip.decompress(path.read_bytes()))
    for detail in data["facts"].get("us-gaap", {}).values():
        for group in detail["units"].values():
            for item in group:
                if item["form"] in ("10-Q", "10-K"):
                    days[item["filed"]] = item["accn"]
    return days


def observation(r, tape, filings, window):
    entry = float(r["open"])
    if not isclose(entry, tape[window[0]][0], rel_tol=1e-9) or not isclose(
            float(r["close"]), tape[window[-1]][2], rel_tol=1e-9):
        raise ValueError("path_changed")
    prior = entry
    peak = -100.
    jumps = []
    for d in window:
        _, high, close = tape[d]
        peak = max(peak, (high/entry-1)*100)
        jumps.append((100*(close/prior-1), d))
        prior = close
    largest, jump_day = max(jumps, key=lambda x: x[0])
    filed = next((d for d in window if d in filings), None)
    return [round(peak, 9), round(largest, 9), jump_day, filed, filings.get(filed)]


def after_entry(root: Path, spy: Path, rows: list, methods: tuple, skip: list[str]):
    grid = [r["Date"][:10] for r in tables(spy) if float(r["Volume"]) > 0]
    grouped = defaultdict(list)
    for r in rows:
        if r["status"] == "complete" and any(r[k] == "bearish" for k in methods):
            grouped[r["symbol"]].append(r)
    stats = {name: defaultdict(list) for name in methods}
    records = {}
    for symbol, sample in sorted(grouped.items()):
        tape = {r["Date"][:10]: (float(r["Open"] or "nan"), float(r["High"] or "nan"), float(r["Close"] or "nan"))
                for r in tables(root/"market"/(symbol+".csv"))}
        filings = reports(root/"facts"/("CIK"+sample[0]["cik"]+".json.gz"))
        for r in sample:
            start = grid.index(r["entry"])
            days = grid[start:start+20]
            if len(days) != 20 or days[-1] != r["exit"]:
                raise ValueError("path_calendar")
            info = observation(r, tape, filings, days)
            records[symbol + r["signal"]] = info
            if r["signal"] in skip:
                continue
            duration = (date.fromisoformat(r["exit"])-date.fromisoformat(r["entry"])).days
            move = float(r["move"])
            pnl = -move-float(r["dividendPct"])-.2-3*duration/365
            for method in methods:
                if r[method] != "bearish":
                    continue
                for key in ("all", "jump" if info[1] >= 10 else "noJump",
                            "spike" if info[0] >= 10 else "noSpike", "filing" if info[3] else "noFiling"):
                    stats[method][key].append((move < 0, pnl))
    results = {}
    for name, groups in stats.items():
        total = sum(min(0., value) for _, value in groups["all"])
        results[name] = {}
        for key in ("all", "jump", "noJump", "spike", "noSpike", "filing", "noFiling"):
            positions = groups[key]
            results[name][key] = {
                "n": len(positions), "hits": sum(hit for hit, _ in positions),
                "lossSharePct": 100*sum(min(0., v) for _, v in positions)/total if total < 0 else None,
                "meanPct": fmean(v for _, v in positions) if positions else None,
            }
    return results, records
