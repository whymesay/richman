"""One expanding, calendar-year ridge fit on older companies only. No holdout labels in scoring."""

import gzip
import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date
from math import fsum, log, log1p
from pathlib import Path
from statistics import pstdev

import numpy as np
import pandas as pd

from backend.equity_composite import Timeline
from scripts.equity_bear.factors import ASSETS, FACTORS, KEYS, assign, cover, load_interest, predict, rank_factors
from scripts.equity_bear.panel import forecast
from scripts.equity_bear.short_interest import dates
from scripts.equity_oos.panel import DAYS, digest

RULE = "yearly-v1"
ADDED = ("idio63", "max21", "reaction", "positionChange")
TERMS = (*FACTORS, "vote", *ADDED)
D = date.fromisoformat
YEARS = tuple(range(2020, 2027))
TRAIN = tuple(i for i in range(DAYS.index(D("2018-02-20")), len(DAYS)-20, 20) if DAYS[i+20].year < YEARS[-1])
GRID = tuple(range(DAYS.index(D("2020-01-02")), len(DAYS)-20, 20))
PLAN = "55d7e2bea9eba9cc041502f5cac18d9e588e715c5b73562229dbd97a88da92af"


def check_plan():
    if digest(Path(__file__).resolve().parents[2] / "docs/equity-external-protocol.md") != PLAN:
        raise ValueError("external_plan_changed")


def holdings(folder: Path, indices: tuple[int, ...]):
    """Use the two preceding *scheduled* batches, even when a company skipped an observation."""
    schedule = [D(x) for x in dates(folder.parent / "parts.json")]
    current = load_interest(folder, [DAYS[i] for i in indices])
    previous, hashes = {}, {}
    cache = {}
    for day, (published, _) in current.items():
        if not published:
            raise ValueError("no_short_interest_settlement")
        hashes[str(published)] = digest(folder / f"{published}.json.gz")
        idx = schedule.index(published)
        older = schedule[idx-2] if idx >= 2 else None
        if older and older not in cache:
            file = folder / f"{older}.json.gz"
            records = defaultdict(list)
            for item in json.loads(gzip.decompress(file.read_bytes())):
                if item["settlementDate"] != str(older):
                    raise ValueError("invalid_position_date")
                if item["marketClassCode"] != "OTC":
                    records[item["symbolCode"]].append(item)
            cache[older] = dict(records)
            hashes[str(older)] = digest(file)
        previous[day] = (older, cache.get(older, {}))
    return current, previous, hashes


def prices(line: Timeline, i: int, filed: date):
    day = DAYS[i]
    if filed >= day:
        raise ValueError("filing_leakage")
    before = DAYS[bisect_left(DAYS, filed)-1]
    after = DAYS[bisect_right(DAYS, filed)]
    record = {"idio63": None, "max21": None, "reaction": None,
              "beforeReport": str(before), "afterReport": str(after)}
    if after <= day and all(x in line.stock and x in line.spy for x in (before, after)):
        record["reaction"] = (log(line.spy[after].close/line.spy[before].close)
                              - log(line.stock[after].close/line.stock[before].close))
    span = DAYS[i-63:i+1]
    if len(span) < 22 or not all(d in line.stock for d in span[-22:]):
        return record
    record["max21"] = max(log(line.stock[b].close/line.stock[a].close)
                          for a, b in zip(span[-22:-1], span[-21:], strict=True))
    if len(span) < 64 or not all(d in line.stock and d in line.spy for d in span):
        return record
    s, m = [[log(table[b].close/table[a].close) for a, b in zip(span[:-1], span[1:], strict=True)]
            for table in (line.stock, line.spy)]
    center = fsum(m)/len(m)
    ss = fsum((v-center)**2 for v in m)
    if ss > 1e-18:
        beta = fsum(u*(v-center) for u, v in zip(s, m, strict=True))/ss
        record["idio63"] = pstdev(x - beta*y for x, y in zip(s, m, strict=True))
    return record


def features(line, issuer, annuals, positions, i):
    current, previous, _ = positions
    row, reason = forecast(line, issuer, annuals, current, i)
    if not row:
        return None, reason
    old = cover(previous[DAYS[i]], issuer.get("aliases", [issuer["symbol"]]))
    change = None
    newer, earlier = row["settlement"], old["settlement"]
    if earlier and row["cover"] is not None and old["cover"] is not None and row["borrowSymbol"] == old["borrowSymbol"]:
        split = any(line.stock[d].split for d in DAYS[bisect_right(DAYS, D(earlier)):bisect_right(DAYS, D(newer))]
                    if d in line.stock)
        if not split:
            change = log1p(row["cover"]) - log1p(old["cover"])
    row.update(prices(line, i, D(row["filed"])))
    row.update(vote={"bullish": -1, "neutral": 0, "bearish": 1}[row["original"]],
               positionChange=change, earlierBatch=earlier, earlierCover=old["cover"])
    return row, reason


def ranks(frame: pd.DataFrame):
    base = rank_factors(frame)
    extras = ["vote", *ADDED]
    if np.isinf(frame[extras].to_numpy(float)).any():
        raise ValueError("nonfinite_input")
    by_date = frame.groupby(KEYS)[extras]
    n = by_date.transform("count")
    centered = (2 * by_date.rank(method="average") - n - 1) / (n-1).where(n > 1)
    return base.join(centered.fillna(0))[list(TERMS)]


def fit(frame: pd.DataFrame, year: int):
    if (year not in YEARS or frame.empty or not frame.group.eq("Dev").all()
            or (frame.exit >= f"{year}-01-01").any() or (frame.exit <= frame.signal).any()
            or frame.duplicated(["signal", "cik"]).any()):
        raise ValueError("invalid_annual_fit")
    # Cross-sectional transforms include all known names. Labels are used only below.
    x = ranks(frame)
    known = frame[frame.move.notna()]
    if known.empty or not np.isfinite(known.move).all():
        raise ValueError("no_training_returns")
    sizes = known.groupby("signal").move.transform("size")
    ordinal = known.groupby("signal").move.rank(ascending=False, method="average")
    tail = ((2*ordinal - sizes - 1) / (sizes - 1).where(sizes > 1)).fillna(0.)
    response = (-np.sign(known.move) + tail) / 2.
    y = (response - response.groupby(known.signal).transform("mean")).to_numpy()
    w = 1 / (known.signal.nunique() * sizes.to_numpy(float))
    matrix = x.loc[known.index].to_numpy(float)
    gram = matrix.T @ (w[:, None] * matrix)
    target = matrix.T @ (w * y)
    beta = np.linalg.solve(gram + np.eye(len(TERMS)) / 3., target)
    if not np.isfinite(beta).all():
        raise ValueError("invalid_weights")
    return {"year": year, "start": known.signal.min(), "end": known.exit.max(), "n": len(known),
            "unknown": len(frame) - len(known), "issuers": int(known.cik.nunique()), "dates": int(known.signal.nunique()),
            "weights": dict(zip(TERMS, (round(float(v), 12) for v in beta), strict=True))}


def train(frame: pd.DataFrame, forbidden: set[str]) -> dict:
    if set(frame.cik) & forbidden:
        raise ValueError("issuer_leakage")
    return {str(year): fit(frame[frame.exit < f"{year}-01-01"], year) for year in YEARS}


def score(frame: pd.DataFrame, models: dict) -> pd.DataFrame:
    used = frame[[*ASSETS, "original", *TERMS]]
    if set(used.group) - {"A", "B"}:
        raise ValueError("unknown_test_cohort")
    fixed = predict(used)
    result = fixed[[*ASSETS, "score", "candidate"]].rename(columns={"score": "fixedScore", "candidate": "fixed"})
    values = ranks(used)
    weights = {}
    for year in used.signal.str[:4].unique():
        model = models[year]
        if (model["year"] != int(year) or model["end"] >= f"{year}-01-01"
                or set(model["weights"]) != set(TERMS)):
            raise ValueError("wrong_training_period")
        weights[year] = model["weights"]
    rows = pd.DataFrame.from_dict(weights, orient="index").loc[used.signal.str[:4], list(TERMS)]
    rows.index = used.index
    effects = values * rows
    if not np.isfinite(effects.to_numpy()).all():
        raise ValueError("incomplete_annual_predictions")
    total = effects.sum(axis=1)
    result["yearlyScore"] = total.round(12)
    result["yearly"] = assign(used, result.yearlyScore)
    for k in TERMS:
        result[k+"Contribution"] = effects[k]
    for k in ADDED:
        result[k+"Rank"] = values[k]
        result[k+"Removed"] = assign(used, (total - effects[k]).round(12))
    return result
