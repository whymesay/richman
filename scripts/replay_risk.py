"""Offline numerical cross-check of archived AAPL and Treasury data. No user archive needed."""

import argparse
from collections import Counter
import csv
from datetime import UTC, datetime
from itertools import pairwise
import json
from math import ceil, sqrt
from pathlib import Path

import numpy as np

from backend.market import MarketData, US_EQUITY_INSTRUMENTS, overview_for
from backend.models import DailyBar, SourceMeta
from backend.research_metrics import PortfolioPosition
from backend.research_public import real_curve, treasury_curve
from backend.research_risk import risk_groups


def _reference_fit(x, y):
    # Full least-squares refits, independent of the application's moment updates.
    if len(y) < 20 or min(np.var(x[:, 1:], axis=0)) < 1e-16 or np.var(y) < 1e-24:
        return None
    if np.corrcoef(x[:, 1:].T)[0, 1] ** 2 >= .9:
        return None
    return np.linalg.lstsq(x, y, rcond=None)[0]


def _check(group, bars, nominal, tips, counts):
    dates = [bar.sessionDate for bar in bars]
    prices = np.array([bar.close for bar in bars])
    returns = 100 * np.diff(prices) / prices[:-1]
    if group.issue or group.start != dates[0] or group.end != dates[-1]:
        raise ValueError(f"missing_equity_session {dates[0]} {dates[-1]}")
    drawdowns = (prices / np.maximum.accumulate(prices) - 1) * 100
    errors = [
        abs(group.maxDrawdownPct - min(drawdowns)),
        abs(group.volatilityPct - np.std(returns, ddof=1) * sqrt(252)),
        abs(group.weakDayMeanPct - np.mean(np.sort(returns)[:ceil(.05 * len(returns))])),
        max(abs(day.drawdownPct - expected) for day, expected in zip(group.path, drawdowns, strict=True)),
    ]
    pairs = [(a, b, change) for (a, b), change in zip(pairwise(dates), returns, strict=True)
             if (b - a).days <= 5 and all(d in nominal and d in tips for d in (a, b))]
    result = group.rateFactors
    if len(pairs) != result.paired:
        raise ValueError("unexpected_pair_count")
    x = np.array([[1., (tips[b] - tips[a]) * 10, (nominal[b] - nominal[a] - tips[b] + tips[a]) * 10]
                  for a, b, _ in pairs])
    y = np.array([change for _, _, change in pairs])
    # Refit from scratch at every possible starting close. A future return
    # accidentally leaking into the stored coefficients must change this check.
    closes = [day for day in dates if day in nominal and day in tips]
    if [row.sessionDate for row in group.rateCheckpoints] != closes:
        raise ValueError("unexpected_checkpoint_dates")
    n = 0
    for row in group.rateCheckpoints:
        while n < len(pairs) and pairs[n][1] <= row.sessionDate:
            n += 1
        if row.paired != n:
            raise ValueError("unexpected_checkpoint_depth")
        fit = _reference_fit(x[:n], y[:n])
        if fit is None:
            if row.fit or not row.issue:
                raise ValueError("unreliable_checkpoint_fit")
            counts["checkpointSuppressed"] += 1
            continue
        saved = row.fit
        if not saved or row.issue or saved.start != pairs[0][0] or saved.through != pairs[n-1][1]:
            raise ValueError("unexpected_checkpoint_period")
        r2 = 1 - np.sum((y[:n] - x[:n] @ fit) ** 2) / np.sum((y[:n] - y[:n].mean()) ** 2)
        errors.extend([abs(saved.interceptPp - fit[0]), abs(saved.realPer10Bp - fit[1]),
                       abs(saved.compensationPer10Bp - fit[2]), abs(saved.rSquared - r2)])
        for column, bounds in enumerate((saved.realRangeBp, saved.compensationRangeBp), start=1):
            shocks = x[:n, column] * 10
            errors.extend((abs(min(shocks) - bounds[0]), abs(max(shocks) - bounds[1])))
        counts["checkpointFits"] += 1
    coefficients = _reference_fit(x, y)
    if coefficients is None:
        if not result.issue or result.real or result.compensation:
            raise ValueError("expected_suppression")
        counts[result.issue] += 1
        return max(errors)
    if result.issue:
        raise ValueError(f"unexpected_suppression {result.issue}")
    counts["fitted"] += 1
    r_squared = 1 - np.sum((y - x @ coefficients) ** 2) / np.sum((y - y.mean()) ** 2)
    errors.append(abs(result.rSquared - r_squared))
    omitted = []
    if len(y) > 20:
        for i in range(len(y)):
            fit = _reference_fit(np.delete(x, i, axis=0), np.delete(y, i))
            counts["refits"] += 1
            if fit is None:
                omitted.clear()
                break
            omitted.append(fit)
    for j, factor in enumerate((result.real, result.compensation), start=1):
        errors.append(abs(factor.per10Bp - coefficients[j]))
        if omitted:
            slopes = [fit[j] for fit in omitted]
            errors.extend([abs(factor.omitOneMin - min(slopes)), abs(factor.omitOneMax - max(slopes))])
        elif factor.omitOneMin is not None or factor.omitOneMax is not None:
            raise ValueError("unexpected_omission_range")
    return max(errors)


def run(aapl: Path, treasury: Path, tips: Path, exhaustive: bool):
    with aapl.open(encoding="utf-8-sig", newline="") as f:
        bars = [DailyBar(sessionDate=row["Date"], **{
            name.lower(): row[f"AAPL.{name}"] for name in ("Open", "Low", "High", "Close", "Volume")
        }) for row in csv.DictReader(f)]
    nominal_xml, real_xml = treasury.read_bytes(), tips.read_bytes()
    ticker = "XNAS:AAPL"
    instrument = next(i for i in US_EQUITY_INSTRUMENTS if i.id == ticker)
    no_news = SourceMeta(source="none", status="empty", through=None, fetchedAt=None)
    position = PortfolioPosition(instrumentId=ticker, quantity=1)
    counts = Counter()
    maximum = 0.
    for i, row in enumerate(bars):
        day = row.sessionDate
        if day.year != 2016:
            continue
        if i < 120:
            raise ValueError("insufficient_history")
        counts["days"] += 1
        at = datetime(day.year, day.month, day.day, 23, 30, tzinfo=UTC)
        rates = treasury_curve(nominal_xml, day).rates
        real = real_curve(real_xml, day).tips
        nominal = {r.sessionDate: r.tenYearPct for r in rates}
        actual = {r.sessionDate: r.realPct for r in real}
        meta = SourceMeta(source="csv", through=at, fetchedAt=at, status="stale")
        snapshot = overview_for(instrument, MarketData(bars[:i + 1], [], meta, no_news))
        for size in (range(20, 121) if exhaustive else (20, 60, 120)):
            groups, missing = risk_groups([position], {ticker: snapshot}, at, size, rates=rates, tips=real)
            if missing or len(groups) != 1:
                raise ValueError(f"missing_position {day}")
            error = _check(groups[0], bars[i - size:i + 1], nominal, actual, counts)
            if not error < 1e-8:
                raise ValueError(f"mismatch {day} {size} {error}")
            maximum = max(maximum, error)
            counts["windows"] += 1
    if counts["days"] != 252 or not counts["fitted"]:
        raise ValueError("incomplete_2016_sample")
    return {**counts, "maxAbsoluteError": float(maximum)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("aapl", type=Path)
    parser.add_argument("treasury", type=Path)
    parser.add_argument("tips", type=Path)
    parser.add_argument("--all-windows", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.aapl, args.treasury, args.tips, args.all_windows)))
