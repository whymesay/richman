"""Joint historical equity sensitivity to real yields and inflation compensation."""

from datetime import date
from itertools import pairwise
from math import fsum, sqrt
from typing import Literal, NamedTuple

from pydantic import BaseModel, FiniteFloat

from .research_real_rates import RealRatePair


class FactorSlope(BaseModel):
    per10Bp: FiniteFloat
    omitOneMin: FiniteFloat | None = None
    omitOneMax: FiniteFloat | None = None


class RateFactors(BaseModel):
    paired: int
    start: date | None
    end: date | None
    issue: Literal["short_history", "flat", "collinear"] | None = None
    factorCorrelation: FiniteFloat | None = None
    rSquared: FiniteFloat | None = None
    real: FactorSlope | None = None
    compensation: FactorSlope | None = None


class PriorFit(BaseModel):
    start: date
    through: date
    interceptPp: FiniteFloat
    realPer10Bp: FiniteFloat
    compensationPer10Bp: FiniteFloat
    rSquared: FiniteFloat
    realRangeBp: tuple[FiniteFloat, FiniteFloat]
    compensationRangeBp: tuple[FiniteFloat, FiniteFloat]


class RateCheckpoint(BaseModel):
    sessionDate: date
    nominalPct: FiniteFloat
    realPct: FiniteFloat
    paired: int
    issue: Literal["short_history", "flat", "collinear"] | None
    fit: PriorFit | None


class _Moments(NamedTuple):
    xx: float
    zz: float
    yy: float
    xz: float
    xy: float
    zy: float


def _products(x, z, y):
    return _Moments(x*x, z*z, y*y, x*z, x*y, z*y)


def _fit(m: _Moments):
    # Centering fits the intercept. Both regressors are in bp, returns in percentage points.
    if m.xx <= 1e-12 or m.zz <= 1e-12 or m.yy <= 1e-20:
        return "flat", None, None
    determinant = m.xx * m.zz - m.xz ** 2
    correlation = max(-1.0, min(1.0, m.xz / sqrt(m.xx * m.zz)))
    # With two factors VIF = 1 / (1 - r²). Suppress the entire fit at VIF >= 10.
    if determinant <= 0.1 * m.xx * m.zz:
        return "collinear", correlation, None
    real = (m.xy * m.zz - m.zy * m.xz) / determinant
    compensation = (m.zy * m.xx - m.xy * m.xz) / determinant
    r2 = (real * m.xy + compensation * m.zy) / m.yy
    return None, correlation, (real * 10, compensation * 10, max(0.0, min(1.0, r2)))


def _pairs(history: list[RealRatePair], dates: list[date], returns: list[float]):
    """No holiday substitution. Each pair must have both quotes at both equity endpoints."""
    quotes = {r.sessionDate: r for r in history}
    if (len(quotes) != len(history) or len(dates) != len(returns) + 1
            or any(b <= a for a, b in pairwise(dates))):
        raise ValueError("invalid_rate_window")
    return [(quotes[a], quotes[b], change * 100) for (a, b), change in zip(pairwise(dates), returns)
            if a in quotes and b in quotes and (b - a).days <= 5]


def _observation(a, b, change):
    return (round((b.realPct - a.realPct) * 100, 8),
            round((b.compensationPct - a.compensationPct) * 100, 8), change)


def rate_checkpoints(history: list[RealRatePair], dates: list[date], returns: list[float]) -> list[RateCheckpoint]:
    """Expanding joint fits as of each potential base close. No subsequent return enters a checkpoint."""
    pairs = _pairs(history, dates, returns)
    observations = {b.sessionDate: _observation(a, b, r) for a, b, r in pairs}
    quotes = {r.sessionDate: r for r in history}
    n = 0
    means = (0., 0., 0.)
    sums = _Moments(*(0.,) * 6)
    results = []
    issue, fit = "short_history", None
    for day in dates:
        if day not in quotes:
            continue
        row = quotes[day]
        if day in observations:
            values = observations[day]
            n += 1
            # Online centered cross-products, including the intercept.
            delta = tuple(v - mean for v, mean in zip(values, means))
            means = tuple(mean + d / n for mean, d in zip(means, delta))
            sums = _Moments(*(s + p * (n - 1) / n for s, p in zip(sums, _products(*delta))))
            if n == 1:
                low = high = values[:2]
            else:
                low = tuple(map(min, low, values))
                high = tuple(map(max, high, values))
            if n >= 20:
                issue, _, slopes = _fit(sums)
                fit = None
                if slopes is not None:
                    real, compensation, r2 = slopes
                    fit = PriorFit(
                        start=pairs[0][0].sessionDate, through=day,
                        interceptPp=means[2] - (means[0] * real + means[1] * compensation) / 10,
                        realPer10Bp=real, compensationPer10Bp=compensation, rSquared=r2,
                        realRangeBp=(low[0], high[0]), compensationRangeBp=(low[1], high[1]),
                    )
        results.append(RateCheckpoint(sessionDate=day, nominalPct=row.nominalPct, realPct=row.realPct,
                                      paired=n, issue=issue, fit=fit))
    return results


def rate_factors(history: list[RealRatePair], dates: list[date], returns: list[float]) -> RateFactors:
    pairs = _pairs(history, dates, returns)
    n = len(pairs)
    result = RateFactors(paired=n, start=pairs[0][0].sessionDate if pairs else None,
                         end=pairs[-1][1].sessionDate if pairs else None)
    if n < 20:
        result.issue = "short_history"
        return result
    rows = [_observation(*pair) for pair in pairs]
    means = [fsum(column) / n for column in zip(*rows)]
    products = [_products(*(v - mean for v, mean in zip(row, means))) for row in rows]
    sums = _Moments(*map(fsum, zip(*products)))
    result.issue, result.factorCorrelation, fit = _fit(sums)
    if fit is None:
        return result
    real, compensation, result.rSquared = fit
    result.real = FactorSlope(per10Bp=real)
    result.compensation = FactorSlope(per10Bp=compensation)
    if n > 20:
        # Recenter after each omission in O(1). Only show the range if every subset is usable.
        slopes = []
        for product in products:
            reduced = _Moments(*(total - item * n / (n - 1) for total, item in zip(sums, product)))
            _, _, subset = _fit(reduced)
            if subset is None:
                return result
            slopes.append(subset)
        for factor, column in zip((result.real, result.compensation), zip(*slopes)):
            factor.omitOneMin, factor.omitOneMax = min(column), max(column)
    return result
