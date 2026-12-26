"""Trailing price dispersion independent of direction, rank and portfolio choices."""

from collections.abc import Sequence
from itertools import pairwise
from math import fsum, isfinite, log
from statistics import pstdev


def residual_volatility_pct(stock: Sequence[float], market: Sequence[float]) -> float | None:
    """Daily residual volatility in percent. Callers must align 64 consecutive session closes."""
    if len(stock) != 64 or len(market) != 64:
        return None
    if any(not (isfinite(p) and 1e-10 <= p <= 1e10) for series in (stock, market) for p in series):
        return None
    x = [log(b/a) for a, b in pairwise(market)]
    y = [log(b/a) for a, b in pairwise(stock)]
    center = fsum(x) / 63
    variance = fsum((r-center)**2 for r in x)
    if variance <= 1e-18:
        return None
    beta = fsum(s*(r-center) for r, s in zip(x, y, strict=True)) / variance
    return 100 * pstdev(s-beta*r for r, s in zip(x, y, strict=True))
