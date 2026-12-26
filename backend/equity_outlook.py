"""Reproducible close-based equity research. No model, quote or provider calls."""

from datetime import date, datetime
from decimal import Decimal, localcontext
from itertools import accumulate, pairwise
from statistics import covariance, median, variance
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat

from .demo import DEMO_SOURCE
from .market import DISPLAY_SESSIONS, current_price_session, equity_calendar
from .models import DailyBar, Overview
from .research_analysis import BENCHMARK_ID
from .research_metrics import trailing_completed_closes
from .research_risk import chaikin_flow

Direction = Literal["bullish", "bearish", "neutral"]
MIN_SESSIONS = 50


class EquitySignal(BaseModel):
    """The three comparisons refer to the same, completed split-adjusted series."""
    direction: Direction
    previousDirection: Direction | None
    sessionDate: date
    close: FiniteFloat
    sma20: FiniteFloat
    sma50: FiniteFloat
    referenceDate: date
    referenceClose: FiniteFloat
    nextSession: date
    nextBullAbove: FiniteFloat
    nextBearBelow: FiniteFloat


class RelativePerformance(BaseModel):
    benchmarkId: str
    source: str
    snapshotId: str
    # Only the consecutive, common sessions from this particular benchmark
    # snapshot. Never infer a missing price from a neighbour's array position.
    closeByDate: dict[date, FiniteFloat]
    return20Pct: FiniteFloat
    excess20Pp: FiniteFloat
    beta60: FiniteFloat | None


class DirectionSample(BaseModel):
    signalDate: date
    direction: Direction
    entryDate: date
    entryOpen: FiniteFloat
    endDate: date
    endClose: FiniteFloat
    returnPct: FiniteFloat
    lowPct: FiniteFloat
    highPct: FiniteFloat
    benchmarkReturnPct: FiniteFloat | None


class DirectionReview(BaseModel):
    horizon: int
    samples: list[DirectionSample]
    medianPct: FiniteFloat | None
    upCount: int
    downCount: int


class EquityOutlook(BaseModel):
    status: Literal["ready", "stale", "unavailable", "insufficient"]
    sessions: int
    signal: EquitySignal | None = None
    directionsByDate: dict[date, Direction] = Field(default_factory=dict)
    return5Pct: FiniteFloat | None = None
    cmf20: FiniteFloat | None = None
    drawdown20Pct: FiniteFloat | None = None
    relative: RelativePerformance | None = None
    reviews: list[DirectionReview] = Field(default_factory=list)


class InstrumentOverview(Overview):
    # A read-time projection only. Do not change the archived snapshot, its ID
    # or the evidence sent to brief interpreters.
    outlook: EquityOutlook | None


class _Closes:
    """Prefix sums keep each comparison constant-time for the full daily replay."""

    def __init__(self, bars: list[DailyBar]):
        self.bars = bars
        # A binary sum can decide a tie by one ULP. Keep enough precision
        # that even an early 1e12 quote cannot mask later prices near 1e-12.
        with localcontext(prec=48):
            values = (Decimal(str(bar.close)) for bar in bars)
            self.totals = list(accumulate(values, initial=Decimal(0)))

    def mean(self, end: int, count: int) -> float:
        return float((self.totals[end] - self.totals[end - count]) / count)

    def limits(self, index: int) -> tuple[float, float]:
        # x > (sum(last n-1) + x) / n iff x > mean(last n-1).
        # The exclusive end works for both historical and next-session levels.
        levels = self.bars[index - 20].close, self.mean(index, 19), self.mean(index, 49)
        return min(levels), max(levels)

    def direction(self, index: int) -> Direction:
        lower, upper = self.limits(index)
        close = self.bars[index].close
        if close > upper:
            return "bullish"
        if close < lower:
            return "bearish"
        return "neutral"

    def latest(self) -> EquitySignal:
        bars, end = self.bars, len(self.bars)
        last = bars[-1].sessionDate
        lower, upper = self.limits(end)
        return EquitySignal(
            direction=self.direction(end - 1),
            previousDirection=self.direction(end - 2) if end > MIN_SESSIONS else None,
            sessionDate=last, close=bars[-1].close, sma20=self.mean(end, 20), sma50=self.mean(end, 50),
            referenceDate=bars[-21].sessionDate, referenceClose=bars[-21].close,
            nextSession=equity_calendar(last.year).next_session(last.isoformat()).date(),
            nextBullAbove=upper, nextBearBelow=lower,
        )


def equity_signal(bars: list[DailyBar]) -> EquitySignal | None:
    """Input must be consecutive completed exchange sessions, oldest first."""
    if len(bars) < MIN_SESSIONS:
        return None
    return _Closes(bars[-(MIN_SESSIONS + 1):]).latest()


def fresh_equity(snapshot: Overview, bars: list[DailyBar], cutoff: datetime, expected: date) -> bool:
    meta = snapshot.marketMeta
    if not bars or meta.status != "fresh" or not meta.through:
        return False
    if meta.source == DEMO_SOURCE:
        return bars[-1].sessionDate == max(bar.sessionDate for bar in snapshot.bars)
    return (bars[-1].sessionDate == expected and meta.through <= cutoff
            and (meta.fetchedAt is None or meta.fetchedAt <= cutoff))


def _pct(start: float, end: float) -> float:
    return (end - start) / start * 100


def _drawdown(bars: list[DailyBar]) -> float:
    peak = bars[0].close
    worst = 0.0
    for bar in bars[1:]:
        peak = max(peak, bar.close)
        worst = min(worst, _pct(peak, bar.close))
    return worst


def _review(bars: list[DailyBar], directions: dict[date, Direction], horizon: int,
            benchmark: dict[date, DailyBar]) -> DirectionReview:
    # Fixed steps from the first eligible close, including neutral signals.
    # Never choose entry dates based on direction or subsequent performance.
    samples = []
    for i in range(MIN_SESSIONS - 1, len(bars) - horizon, horizon):
        entry, end = bars[i + 1], bars[i + horizon]
        if not entry.low <= entry.open <= entry.high:
            continue
        held = bars[i + 1:i + horizon + 1]
        first, last = benchmark.get(entry.sessionDate), benchmark.get(end.sessionDate)
        market = _pct(first.open, last.close) if first and last and first.low <= first.open <= first.high else None
        samples.append(DirectionSample(
            signalDate=bars[i].sessionDate, direction=directions[bars[i].sessionDate],
            entryDate=entry.sessionDate, entryOpen=entry.open, endDate=end.sessionDate, endClose=end.close,
            returnPct=_pct(entry.open, end.close),
            lowPct=_pct(entry.open, min(bar.low for bar in held)),
            highPct=_pct(entry.open, max(bar.high for bar in held)),
            benchmarkReturnPct=market,
        ))
    return DirectionReview(
        horizon=horizon, samples=samples, medianPct=median(item.returnPct for item in samples) if samples else None,
        upCount=sum(item.returnPct > 0 for item in samples), downCount=sum(item.returnPct < 0 for item in samples),
    )


def _aligned_benchmark(
    snapshot: Overview, bars: list[DailyBar], benchmark: Overview | None, now: datetime, expected: date,
) -> list[DailyBar]:
    if (not benchmark or snapshot.instrument.id == BENCHMARK_ID or benchmark.instrument.id != BENCHMARK_ID
            or benchmark.instrument.assetClass != "equity" or snapshot.instrument.currency != "USD"
            or benchmark.instrument.currency != "USD" or (snapshot.marketMeta.source == DEMO_SOURCE)
            != (benchmark.marketMeta.source == DEMO_SOURCE)):
        return []
    reference = trailing_completed_closes(benchmark, now, len(bars))
    if len(reference) < 21 or not fresh_equity(benchmark, reference, now, expected):
        return []
    if any(left.sessionDate != right.sessionDate for left, right in zip(reversed(bars), reversed(reference))):
        return []
    return reference


def _relative(bars: list[DailyBar], benchmark: Overview, reference: list[DailyBar]) -> RelativePerformance:
    benchmark_return = _pct(reference[-21].close, reference[-1].close)
    beta = None
    if len(reference) >= 61:
        market = [_pct(a.close, b.close) for a, b in pairwise(reference[-61:])]
        spread = variance(market)
        if spread > 0:
            moves = [_pct(a.close, b.close) for a, b in pairwise(bars[-61:])]
            beta = covariance(moves, market) / spread
    return RelativePerformance(
        benchmarkId=BENCHMARK_ID, source=benchmark.marketMeta.source, snapshotId=benchmark.snapshotId,
        closeByDate={row.sessionDate: row.close for row in reference},
        return20Pct=benchmark_return, excess20Pp=_pct(bars[-21].close, bars[-1].close) - benchmark_return,
        beta60=beta,
    )


def equity_outlook(snapshot: Overview, benchmark: Overview | None, now: datetime) -> EquityOutlook | None:
    if snapshot.instrument.assetClass != "equity":
        return None
    expected = current_price_session("equity", now, completed_equity=True)
    bars = trailing_completed_closes(snapshot, now, DISPLAY_SESSIONS)
    if not bars:
        return EquityOutlook(status="unavailable", sessions=0)
    if not fresh_equity(snapshot, bars, now, expected):
        return EquityOutlook(status="stale", sessions=len(bars))
    if len(bars) < MIN_SESSIONS:
        return EquityOutlook(status="insufficient", sessions=len(bars))
    reference = _aligned_benchmark(snapshot, bars, benchmark, now, expected)
    market = {bar.sessionDate: bar for bar in reference}
    closes = _Closes(bars)
    signal = closes.latest()
    # One date-keyed series for inspecting a candle and for every replay
    # horizon. No signal may use closes beyond the date it labels.
    directions = {bars[i].sessionDate: closes.direction(i)
                  for i in range(MIN_SESSIONS - 1, len(bars))}
    return EquityOutlook(
        status="ready", sessions=len(bars), signal=signal, return5Pct=_pct(bars[-6].close, signal.close),
        directionsByDate=directions,
        cmf20=chaikin_flow(bars, 20), drawdown20Pct=_drawdown(bars[-21:]),
        relative=_relative(bars, benchmark, reference) if reference and benchmark else None,
        reviews=[_review(bars, directions, horizon, market) for horizon in (5, 20)],
    )
