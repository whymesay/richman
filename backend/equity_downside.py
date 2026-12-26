"""Shared as-of inputs and frozen downside inference. Fitting only happens offline."""

from datetime import date
from hashlib import sha256
from math import exp, fsum, isfinite, log, sqrt, tanh
from statistics import fmean
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from .equity_composite import Timeline
from .equity_outlook import Direction

VERSION = "downside-v2"
TEST_START = date(2022, 1, 1)
# Ordered, versioned and shared by the offline panel and the single-symbol live read.
FACTORS = (
    "relative5", "relative15", "relative232", "distance50", "drawdown252",
    "residualVol60", "volRatio", "volumeRatio", "market20", "market200", "marketVol20",
    "salesGrowth", "marginChange", "cashDirection", "peRank", "earningsYield",
)
MARKET_FACTORS = {"market20", "market200", "marketVol20"}


def unseen(cik: str) -> bool:
    if len(cik) != 10 or not cik.isascii() or not cik.isdigit():
        raise ValueError("downside_cik")
    return sha256(cik.encode("ascii")).digest()[0] % 4 == 0


def _vol(values: list[float]) -> float:
    center = fmean(values)
    return sqrt(fsum((x - center) ** 2 for x in values) / len(values))


def features(line: Timeline, index: int) -> tuple[float, ...] | None:
    """No prices after the signal close. A missing date never shortens the lookback."""
    if index < 252 or index >= len(line.calendar):
        return None
    days = line.calendar[index - 252:index + 1]
    call = line.calls.get(days[-1])
    if not call or call.issue or not call.direction:
        return None
    report = line.filings[call.financialDate]
    try:
        bars = [line.stock[d] for d in days]
        prices = [b.close for b in bars]
        spy = [line.spy[d].close for d in days]
        volume = [b.volume for b in bars]
    except KeyError:
        return None
    if any(v is None or not isfinite(v) or v <= 0 for v in volume):
        return None

    def relative(start: int, end: int) -> float:
        return log(prices[end] / prices[start]) - log(spy[end] / spy[start])

    moves = [log(prices[i] / prices[i - 1]) for i in range(-60, 0)]
    market = [log(spy[i] / spy[i - 1]) for i in range(-60, 0)]
    long_vol = _vol(moves)
    if not long_vol:
        return None
    cash = report.cashChange or 0
    # Fixed saturation scales limit the influence of exceptional growth rates,
    # tiny earnings and corporate actions. Scaling moments are training-only.
    return (
        tanh(relative(-6, -1) / .06), tanh(relative(-21, -6) / .10),
        tanh(relative(0, -21) / .35), tanh(log(prices[-1] / call.sma50) / .12),
        tanh(log(prices[-1] / max(prices[-252:])) / .30),
        tanh(_vol([a - b for a, b in zip(moves, market)]) / .03),
        tanh(_vol(moves[-20:]) / long_vol - 1),
        tanh(log(fmean(volume[-5:]) / fmean(volume[-60:-5]))),
        tanh(log(spy[-1] / spy[-21]) / .07), tanh(log(spy[-1] / fmean(spy[-200:])) / .15),
        tanh(_vol(market[-20:]) / .02), tanh(report.growthPct / 30),
        tanh(report.marginChangePp / 5), float((cash > 0) - (cash < 0)),
        call.peRankPct / 100, tanh(10 / call.pe),
    )


class Term(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    center: FiniteFloat
    scale: FiniteFloat = Field(gt=0)
    weight: FiniteFloat


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rule: Literal["downside-v2"] = VERSION
    trainedThrough: date
    trainingWindows: int = Field(gt=0)
    trainingDays: int = Field(gt=0)
    trainingIssuers: int = Field(gt=0)
    intercept: FiniteFloat
    bullBelow: FiniteFloat = Field(gt=0, le=.45)
    bearAbove: FiniteFloat = Field(ge=.50, lt=1)
    terms: tuple[Term, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if tuple(term.name for term in self.terms) != FACTORS or self.trainedThrough >= TEST_START:
            raise ValueError("downside_training_contract")
        return self

    def predict(self, vector: tuple[float, ...]) -> tuple[float, Direction, tuple[float, ...]]:
        contributions = tuple((x - t.center) / t.scale * t.weight for t, x in zip(self.terms, vector, strict=True))
        logit = self.intercept + fsum(contributions)
        if not isfinite(logit):
            raise ValueError("downside_nonfinite")
        score = 1 / (1 + exp(-max(-40.0, min(40.0, logit))))
        direction = "bearish" if score >= self.bearAbove else "bullish" if score <= self.bullBelow else "neutral"
        return score, direction, contributions
