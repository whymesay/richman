"""Descriptive rate sensitivity for completed US equity returns. No forecast or model invocation."""

from datetime import date
from itertools import pairwise
from math import sqrt
from statistics import covariance, variance

from pydantic import BaseModel, FiniteFloat


class TreasuryDay(BaseModel):
    sessionDate: date
    twoYearPct: FiniteFloat
    tenYearPct: FiniteFloat
    threeMonthPct: FiniteFloat | None = None
    fiveYearPct: FiniteFloat | None = None
    thirtyYearPct: FiniteFloat | None = None


class RateMove(BaseModel):
    start: date
    end: date
    moveBp: FiniteFloat
    groupReturnPct: FiniteFloat


class RateExposure(BaseModel):
    paired: int
    start: date | None
    end: date | None
    correlation: FiniteFloat | None = None
    slopePpPer10Bp: FiniteFloat | None = None
    largestMoves: list[RateMove]


def rate_exposure(history: list[TreasuryDay], dates: list[date], returns: list[float]) -> RateExposure:
    """Pair each return with yield observations on its exact start and end dates.

    Report the slope of the least-squares fit with intercept in percentage
    points per 10 basis points. Never bridge a missing day or fill holidays.
    """
    by_day = {row.sessionDate: row.tenYearPct for row in history}
    if len(by_day) != len(history) or len(dates) != len(returns) + 1:
        raise ValueError("invalid_rate_window")
    pairs = [
        RateMove(start=start, end=end, moveBp=round((by_day[end] - by_day[start]) * 100, 8),
                 groupReturnPct=change * 100)
        for (start, end), change in zip(pairwise(dates), returns)
        if start in by_day and end in by_day
    ]
    result = RateExposure(paired=len(pairs), start=pairs[0].start if pairs else None,
                          end=pairs[-1].end if pairs else None,
                          largestMoves=sorted((p for p in pairs if p.moveBp), key=lambda p: -abs(p.moveBp))[:5])
    if len(pairs) < 20:
        return result
    moves = [p.moveBp for p in pairs]
    changes = [p.groupReturnPct for p in pairs]
    var_x, var_y = variance(moves), variance(changes)
    if var_x <= 1e-16 or var_y <= 1e-26:
        return result
    cov = covariance(moves, changes)
    result.slopePpPer10Bp = 10 * cov / var_x
    result.correlation = min(1.0, max(-1.0, cov / sqrt(var_x * var_y)))
    return result
