"""Single prespecified cross-sectional model. Each cohort keeps both original quotas every date."""

import gzip
import json
from bisect import bisect_right
from collections import defaultdict
from datetime import date
from math import fsum, isfinite, log, sqrt
from pathlib import Path

import numpy as np
import pandas as pd

from backend.company_financials import Filing
from backend.equity_composite import Timeline
from scripts.equity_oos.metrics import DIRECTIONS
from scripts.equity_oos.panel import DAYS

from .short_interest import dates

RULE = "breadth-v3"
# Positive = relatively bearish, including for the terms whose raw values are positive when favorable.
BLOCKS = {
    "position": {"cover": 1.0},
    "quality": {"accrual": 1/3, "investment": 1/3, "profit": -1/3},
    "business": {"margin": -.5, "yield": -.5},
    "path": {"drift": -2/3, "reversal": 1/3},
}
FACTORS = tuple(name for members in BLOCKS.values() for name in members)
KEYS = ["signal", "group"]
ASSETS = [*KEYS, "cik"]
WEIGHTS = {key: weight / len(BLOCKS) for members in BLOCKS.values() for key, weight in members.items()}


def settlement(schedule: list[date], day: date) -> date | None:
    """Use a common publication buffer even if an individual observation is missing."""
    for prior in reversed(schedule[:bisect_right(schedule, day)]):
        days = (day - prior).days
        if days > 40:
            return None
        if days >= 15 and bisect_right(DAYS, day) - bisect_right(DAYS, prior) >= 10:
            return prior
    return None


def load_interest(folder: Path, signals: list[date]) -> dict[date, tuple[date | None, dict]]:
    schedule = [date.fromisoformat(d) for d in dates(folder.parent / "parts.json")]
    archive = {}
    observations = {}
    for day in signals:
        prior = settlement(schedule, day)
        if prior is not None and prior not in archive:
            data = json.loads(gzip.decompress((folder / f"{prior}.json.gz").read_bytes()))
            index = defaultdict(list)
            for r in data:
                if r["settlementDate"] != str(prior):
                    raise ValueError("wrong_settlement")
                if r["marketClassCode"] != "OTC":
                    index[r["symbolCode"]].append(r)
            archive[prior] = dict(index)
        observations[day] = (prior, archive.get(prior, {}))
    return observations


def cover(snapshot: tuple[date | None, dict], aliases: list[str]) -> dict:
    prior, data = snapshot
    records = [r for alias in aliases for r in data.get(alias, [])]
    info = {"settlement": str(prior) if prior else None, "borrowSymbol": None, "positionCount": None,
            "dailyVolume": None, "cover": None, "interestStatus": "absent"}
    if len(records) != 1:
        info["interestStatus"] = "ambiguous" if records else "absent"
        return info
    r = records[0]
    quantity, volume = r["currentShortPositionQuantity"], r["averageDailyVolumeQuantity"]
    if r["stockSplitFlag"]:
        info["interestStatus"] = "split"
    elif (quantity is None or volume is None or not isfinite(quantity) or not isfinite(volume)
          or quantity < 0 or volume <= 0):
        info["interestStatus"] = "invalid"
    else:
        info.update(interestStatus="ok", borrowSymbol=r["symbolCode"], positionCount=quantity,
                    dailyVolume=volume, cover=quantity / volume)
    return info


def quality(annuals: list[Filing], day: date) -> dict:
    record = dict(annualEnd=None, annualFiled=None, annualRef=None, assets=None, priorAssets=None,
                  priorEnd=None, priorFiled=None, priorRef=None, netIncome=None, operatingCash=None,
                  operatingIncome=None, accrual=None, investment=None, profit=None)
    known = sorted((r for r in annuals if r.source == "sec" and r.period == "annual" and r.filedKnown
                    and r.filed < day and r.start and r.url), key=lambda r: (r.end, r.filed, r.reference), reverse=True)
    if not known or (day - known[0].end).days > 550:
        return record
    f = known[0]
    record.update(annualEnd=str(f.end), annualFiled=str(f.filed), annualRef=f.reference,
                  assets=f.assets, netIncome=f.net, operatingCash=f.cash, operatingIncome=f.operating)
    if not f.assets or f.assets <= 0:
        return record
    if f.net is not None and f.cash is not None:
        record["accrual"] = (f.net - f.cash) / f.assets
    if f.operating is not None:
        record["profit"] = f.operating / f.assets
    prev = next((r for r in known if 350 <= (f.end - r.end).days <= 380), None)
    if prev and prev.assets and prev.assets > 0:
        record.update(priorEnd=str(prev.end), priorFiled=str(prev.filed), priorRef=prev.reference,
                      priorAssets=prev.assets, investment=f.assets / prev.assets - 1)
    return record


def technical(line: Timeline, index: int) -> dict:
    record = dict(drift=None, reversal=None, beta=None)
    if index < 252:
        return record
    days = line.calendar[index-252:index+1]
    try:
        prices = [line.stock[d].close for d in days]
        spy = [line.spy[d].close for d in days]
    except KeyError:
        return record
    record["reversal"] = log(prices[-1] / prices[-6]) - log(spy[-1] / spy[-6])
    n = 231
    stock = [log(prices[i+1] / prices[i]) for i in range(n)]
    market = [log(spy[i+1] / spy[i]) for i in range(n)]
    center = fsum(market) / n
    dx = [m - center for m in market]
    ss = fsum(x*x for x in dx)
    if ss < 1e-18:
        return record
    beta = fsum(s * x for s, x in zip(stock, dx, strict=True)) / ss
    record["beta"] = beta
    residual = [s - beta * m for s, m in zip(stock, market, strict=True)]
    avg = fsum(residual) / n
    risk = sqrt(fsum((x - avg)**2 for x in residual))
    if risk > 1e-10:
        record["drift"] = fsum(residual) / risk
    return record


def rank_factors(rows: pd.DataFrame) -> pd.DataFrame:
    """Centered midranks on available inputs only. Missing factors contribute zero without renormalization."""
    data = rows[[*ASSETS, *FACTORS]]
    if data.empty or data.duplicated(["signal", "cik"]).any() or not data.index.is_unique:
        raise ValueError("repeated_asset")
    if data[ASSETS].isna().any().any() or np.isinf(data[list(FACTORS)].to_numpy(float)).any():
        raise ValueError("bad_factor_panel")
    groups = data.groupby(KEYS, sort=False)[list(FACTORS)]
    n = groups.transform("count")
    r = groups.rank(method="average")
    return ((r - 1) * 2 / (n - 1).where(n > 1) - 1).fillna(0.0)


def assign(rows: pd.DataFrame, scores: pd.Series) -> pd.Series:
    """Match long and short quotas on the pre-outcome universe, never on just the survivors."""
    data = rows[[*ASSETS, "original"]]
    if (data.empty or not data.index.is_unique or not data.index.equals(scores.index)
            or data.duplicated(["signal", "cik"]).any() or not np.isfinite(scores).all()
            or not data.original.isin(DIRECTIONS).all() or data[ASSETS].isna().any().any()):
        raise ValueError("invalid_quota_input")
    data = data.assign(score=scores)
    selected = pd.Series("neutral", index=data.index, dtype="str")
    for _, group in data.groupby(KEYS, sort=True):
        shorts = int(group.original.eq("bearish").sum())
        longs = int(group.original.eq("bullish").sum())
        high = group.sort_values(["score", "cik"], ascending=[False, True]).index[:shorts]
        low = group.drop(high).sort_values(["score", "cik"]).index[:longs]
        selected.loc[high] = "bearish"
        selected.loc[low] = "bullish"
    return selected


def predict(rows: pd.DataFrame) -> pd.DataFrame:
    # Explicit allowlist: the current price-direction votes determine quota counts only.
    data = rows[[*ASSETS, "original", *FACTORS]]
    ranks = rank_factors(data)
    effects = ranks.mul(pd.Series(WEIGHTS), axis=1)
    scores = effects.sum(axis=1).round(12)
    result = data[ASSETS].copy()
    result["score"] = scores
    result["candidate"] = assign(data, scores)
    for key in FACTORS:
        result[key + "Rank"] = ranks[key]
    for key, members in BLOCKS.items():
        part = effects[list(members)].sum(axis=1)
        result[key + "Contribution"] = part
        result[key + "Removed"] = assign(data, (effects.sum(axis=1) - part).round(12))
    return result
