"""Pre-scheduled, non-overlapping evaluations. Return dates never select a direction."""

from bisect import bisect_left
from collections import Counter
from datetime import date
from math import sqrt
from statistics import median
from typing import Literal

from pydantic import BaseModel, FiniteFloat, PrivateAttr

from .equity_composite import CompositeCall, Timeline, agree, pct
from .equity_history import FIRST_EVALUATION, RECENT
from .equity_outlook import Direction

type Horizon = Literal[5, 20, 60]


class Outcome(BaseModel):
    call: CompositeCall
    entryDate: date
    entryOpen: FiniteFloat
    endDate: date
    endClose: FiniteFloat
    returnPct: FiniteFloat
    spyReturnPct: FiniteFloat
    lowPct: FiniteFloat
    highPct: FiniteFloat
    correct: bool | None


class HitRate(BaseModel):
    count: int
    hits: int
    ratePct: FiniteFloat | None
    low95Pct: FiniteFloat | None
    high95Pct: FiniteFloat | None


class Side(HitRate):
    medianReturnPct: FiniteFloat | None
    medianExcessPp: FiniteFloat | None
    medianAdversePct: FiniteFloat | None
    worstAdversePct: FiniteFloat | None


class AnnualCount(BaseModel):
    year: int
    bullish: int = 0
    bearish: int = 0
    hits: int = 0
    rises: int = 0


class Headline(BaseModel):
    """Keep full diagnostics out of the directory's repeated per-company rows."""
    accuracy: HitRate
    bullish: Side
    bearish: Side
    alwaysUp: HitRate


class Accuracy(Headline):
    firstDate: date | None
    lastDate: date | None
    scheduled: int
    skipped: dict[str, int]
    neutral: int
    flat: int
    signalDays: int
    daysAhead: int
    daysBehind: int
    unconfirmedBullish: HitRate
    unconfirmedBearish: HitRate
    upRecall: HitRate
    downRecall: HitRate
    balancedPct: FiniteFloat | None
    annual: list[AnnualCount]
    relative: HitRate
    trend: HitRate
    trendFiltered: HitRate
    trendKept: HitRate
    added: HitRate
    coveragePct: FiniteFloat | None
    offsets: int = 0
    minOffsetPct: FiniteFloat | None = None
    maxOffsetPct: FiniteFloat | None = None
    offsetsAhead: int = 0
    minLeadPp: FiniteFloat | None = None
    maxLeadPp: FiniteFloat | None = None
    # Each triple is (calls, correct, actual rises) at the same calendar offset.
    _phases: tuple[tuple[int, int, int], ...] = PrivateAttr(default=())

    def set_phases(self, phases: tuple[tuple[int, int, int], ...]) -> None:
        self._phases = phases
        rates = [100 * w / n for n, w, _ in phases if n]
        leads = [100 * (w - up) / n for n, w, up in phases if n]
        self.offsets = len(rates)
        self.offsetsAhead = sum(gap > 0 for gap in leads)
        if len(rates) > 1:
            self.minOffsetPct, self.maxOffsetPct = min(rates), max(rates)
            self.minLeadPp, self.maxLeadPp = min(leads), max(leads)


class Validation(BaseModel):
    horizon: Horizon
    boundary: date
    full: Accuracy
    early: Accuracy
    recent: Accuracy
    crossing: int
    samples: list[Outcome]


def hit(direction: Direction, move: float) -> bool:
    return direction == "bullish" and move > 0 or direction == "bearish" and move < 0


def rate(hits: int, count: int) -> HitRate:
    if count == 0:
        return HitRate(hits=0, count=0, ratePct=None, low95Pct=None, high95Pct=None)
    # Wilson score interval, not a probability forecast. Independence is
    # only an approximation for repeated observations of a single stock.
    p = hits / count
    z = 1.959963984540054
    k = z * z / count
    center = (p + k / 2) / (1 + k)
    radius = z / (1 + k) * sqrt((p * (1 - p) + k / 4) / count)
    return HitRate(hits=hits, count=count, ratePct=100 * p,
                   low95Pct=0 if not hits else (center - radius) * 100,
                   high95Pct=100 if hits == count else (center + radius) * 100)


def _side(samples: list[Outcome], direction: Direction) -> Side:
    filtered = [s for s in samples if s.call.direction == direction]
    adverse = [-s.lowPct if direction == "bullish" else s.highPct for s in filtered]
    return Side(**dict(rate(sum(bool(s.correct) for s in filtered), len(filtered))),
                medianReturnPct=median(s.returnPct for s in filtered) if filtered else None,
                medianExcessPp=median(s.returnPct - s.spyReturnPct for s in filtered) if filtered else None,
                medianAdversePct=median(adverse) if adverse else None, worstAdversePct=max(adverse, default=None))


def _trend(samples: list[Outcome]) -> HitRate:
    return rate(sum(hit(s.call.trend, s.returnPct) for s in samples), len(samples))


def _unconfirmed(samples: list[Outcome]) -> tuple[HitRate, HitRate]:
    # Compare within price direction: a different long/short mix can change
    # overall accuracy even when both sides individually get worse.
    counts, wins = Counter(), Counter()
    for sample in samples:
        c = sample.call
        if c.direction != "neutral" or c.trend is None or c.strength is None:
            continue
        price = agree(c.trend, c.strength)
        if price != "neutral":
            counts[price] += 1
            wins[price] += hit(price, sample.returnPct)
    return rate(wins["bullish"], counts["bullish"]), rate(wins["bearish"], counts["bearish"])


def summarize(samples: list[Outcome], missing: Counter[str]) -> Accuracy:
    calls = [s for s in samples if s.correct is not None]
    technical = [s for s in samples if s.call.trend in ("bullish", "bearish")]
    kept = [s for s in technical if s.correct is not None]
    filtered = [s for s in technical if s.correct is None]
    added = [s for s in calls if s.call.trend == "neutral"]
    n = len(calls)
    scheduled = len(samples) + missing.total()
    rises = sum(s.returnPct > 0 for s in calls)
    falls = sum(s.returnPct < 0 for s in calls)
    long, short = _side(calls, "bullish"), _side(calls, "bearish")
    other_long, other_short = _unconfirmed(samples)
    years = {}
    day_leads = Counter()
    for sample in calls:
        day_leads[sample.call.sessionDate] += int(sample.correct) - (sample.returnPct > 0)
        year = sample.endDate.year
        if year not in years:
            years[year] = AnnualCount(year=year)
        y = years[year]
        y.bullish += sample.call.direction == "bullish"
        y.bearish += sample.call.direction == "bearish"
        y.hits += int(sample.correct)
        y.rises += sample.returnPct > 0
    return Accuracy(
        firstDate=min((s.call.sessionDate for s in samples), default=None),
        lastDate=max((s.endDate for s in samples), default=None),
        scheduled=scheduled, skipped=dict(missing), neutral=len(samples) - n,
        signalDays=len(day_leads), daysAhead=sum(d > 0 for d in day_leads.values()),
        daysBehind=sum(d < 0 for d in day_leads.values()),
        unconfirmedBullish=other_long, unconfirmedBearish=other_short,
        accuracy=rate(sum(bool(s.correct) for s in calls), n),
        bullish=long, bearish=short, flat=n - rises - falls,
        upRecall=rate(long.hits, rises), downRecall=rate(short.hits, falls),
        annual=[years[y] for y in sorted(years, reverse=True)],
        balancedPct=50 * (long.hits / rises + short.hits / falls) if rises and falls else None,
        alwaysUp=rate(rises, n),
        relative=rate(sum(hit(s.call.direction, s.returnPct - s.spyReturnPct) for s in calls), n),
        trend=_trend(technical), trendFiltered=_trend(filtered), trendKept=_trend(kept),
        added=rate(sum(bool(s.correct) for s in added), len(added)),
        coveragePct=100 * n / scheduled if scheduled else None,
    )


def pool(reviews: list[Validation], group: Literal["full", "early", "recent"]) -> Accuracy:
    if len({(r.horizon, r.boundary) for r in reviews}) != 1:
        raise ValueError("equity_inconsistent_windows")
    parts = [getattr(r, group) for r in reviews]
    skipped = Counter()
    for part in parts:
        skipped.update(part.skipped)
    samples = [s for r in reviews for s in r.samples if group == "full" or
               (group == "recent" and s.call.sessionDate >= r.boundary) or
               (group == "early" and s.endDate < r.boundary)]
    stats = summarize(samples, skipped)
    # Stocks on the same date can move together. Never advertise a pooled
    # binomial interval or sum across overlapping phases.
    for value in vars(stats).values():
        if isinstance(value, HitRate):
            value.low95Pct = value.high95Pct = None
    stats.set_phases(tuple(tuple(map(sum, zip(*batch))) for batch in zip(*(p._phases for p in parts), strict=True)))
    return stats


def _outcome(line: Timeline, i: int, horizon: int) -> Outcome:
    days = line.calendar
    call = line.calls[days[i]]
    held = [line.stock[day] for day in days[i + 1:i + horizon + 1]]
    entry, end = held[0], held[-1]
    change = pct(entry.open, end.close)
    return Outcome(
        call=call, entryDate=entry.sessionDate, entryOpen=entry.open, endDate=end.sessionDate, endClose=end.close,
        returnPct=change, spyReturnPct=pct(line.spy[entry.sessionDate].open, line.spy[end.sessionDate].close),
        lowPct=pct(entry.open, min(b.low for b in held)), highPct=pct(entry.open, max(b.high for b in held)),
        correct=None if call.direction == "neutral" else hit(call.direction, change),
    )


def validate(line: Timeline, horizon: Horizon = 20) -> Validation:
    if horizon not in (5, 20, 60):
        raise ValueError("equity_horizon")
    days = line.calendar
    start = bisect_left(days, FIRST_EVALUATION)
    first = bisect_left(days, line.history.bars[0].sessionDate)
    split = bisect_left(days, RECENT)
    samples = [[], [], []]
    skipped = [Counter(), Counter(), Counter()]
    # All possible phases share the exact same rules and admission gates.
    # Only phase zero contributes to hit counts. The phases overlap.
    totals = [[0] * horizon for _ in samples]
    wins = [[0] * horizon for _ in samples]
    rises = [[0] * horizon for _ in samples]
    last_gap = -1
    for i in range(len(days) - 1, max(first, start) - 1, -1):
        day = days[i]
        gap = day not in line.stock or day not in line.spy
        future_missing = i < last_gap <= i + horizon
        if gap:
            last_gap = i
        if i + horizon >= len(days):
            continue
        phase = (i - start) % horizon
        buckets = (0, 1) if i + horizon < split else (0, 2) if i >= split else (0,)
        call = line.calls.get(day)
        issue = (call.issue if call else "prices") or ("window" if future_missing or gap else None)
        if issue:
            if not phase:
                for k in buckets:
                    skipped[k][issue] += 1
            continue
        if call.direction != "neutral":
            move = line.stock[days[i + horizon]].close - line.stock[days[i + 1]].open
            for k in buckets:
                totals[k][phase] += 1
                wins[k][phase] += hit(call.direction, move)
                rises[k][phase] += move > 0
        if not phase:
            outcome = _outcome(line, i, horizon)
            for k in buckets:
                samples[k].append(outcome)
    reports = []
    for k in range(3):
        stats = summarize(samples[k], skipped[k])
        stats.set_phases(tuple(zip(totals[k], wins[k], rises[k])))
        reports.append(stats)
    full, early, recent = reports
    return Validation(horizon=horizon, boundary=RECENT, full=full, early=early, recent=recent,
                      crossing=full.scheduled - early.scheduled - recent.scheduled, samples=samples[0])
