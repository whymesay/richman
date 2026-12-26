"""Price and business must agree. The rules are fixed, not fitted to future returns."""

from bisect import bisect_left, bisect_right, insort
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .company_financials import Filing
from .equity_fundamentals import Fundamentals, financial_points
from .equity_history import EquityHistory, HistoryBar, sessions
from .equity_outlook import MIN_SESSIONS, Direction, _Closes
from .research_analysis import BENCHMARK_ID

RULE = "consensus-v1"
PE_DAYS = 756
MIN_PE = 252
MAX_REPORT_AGE = 150
RELATIVE_THRESHOLD = 2.0
type Issue = Literal[
    "prices", "stale", "shortHistory", "benchmark", "filing", "oldFiling", "incomparable",
    "split", "earnings", "nonPositive", "peHistory",
]


# One of these is built for every session, including days that never become
# review samples. Pydantic validates the record in its public response models.
@dataclass(slots=True)
class CompositeCall:
    sessionDate: date
    close: FiniteFloat
    direction: Direction | None = None
    issue: Issue | None = None
    trend: Direction | None = None
    strength: Direction | None = None
    operations: Direction | None = None
    valuation: Direction | None = None
    return20Pct: FiniteFloat | None = None
    spy20Pct: FiniteFloat | None = None
    sma20: FiniteFloat | None = None
    sma50: FiniteFloat | None = None
    financialDate: date | None = None
    pe: FiniteFloat | None = None
    peRankPct: FiniteFloat | None = None
    peMedian: FiniteFloat | None = None
    peDays: int = 0


class Scenario(BaseModel):
    priceChangePct: int
    epsChangePct: int
    price: FiniteFloat
    eps: FiniteFloat
    pe: FiniteFloat
    peRankPct: FiniteFloat
    trend: Direction
    strength: Direction
    valuation: Direction
    direction: Direction


@dataclass(slots=True)
class Timeline:
    history: EquityHistory
    benchmark: EquityHistory | None
    filings: dict[date, Fundamentals]
    calls: dict[date, CompositeCall]
    stock: dict[date, HistoryBar]
    spy: dict[date, HistoryBar]
    calendar: tuple[date, ...]


def vote(n: float, band: float = 0) -> Direction:
    # Subtracting two independently computed percentage changes can move a
    # tie by a few ULPs. Do not turn exactly two percentage points into a vote.
    return "bullish" if n > band + 1e-10 else "bearish" if n < -band - 1e-10 else "neutral"


def agree(left: Direction, right: Direction) -> Direction:
    return left if left == right or right == "neutral" else right if left == "neutral" else "neutral"


def consensus(trend: Direction, strength: Direction, operations: Direction, valuation: Direction) -> Direction:
    # A neutral vote can be confirmed by its partner; disagreement cancels
    # the pair. No number of correlated price signals can outvote the business.
    price, business = agree(trend, strength), agree(operations, valuation)
    return price if price == business else "neutral"


def _operations(report: Fundamentals) -> Direction | None:
    values = report.growthPct, report.marginChangePp, report.operatingChange
    if None in values:
        return None
    return ("bullish" if sum(n > 0 for n in values) >= 2 else
            "bearish" if sum(n < 0 for n in values) >= 2 else "neutral")


def _valuation(call: CompositeCall, report: Fundamentals | None, past: list[float]) -> Issue | None:
    if not report:
        return "filing"
    call.financialDate = report.available
    if (call.sessionDate - report.end).days > MAX_REPORT_AGE:
        return "oldFiling"
    call.operations = _operations(report)
    if not report.terms:
        return "incomparable"
    if any(t.splitDivisor is None for t in report.terms):
        return "split"
    if report.eps is None:
        return "earnings"
    if report.eps <= 0:
        return "nonPositive"
    multiple = call.close / report.eps
    if not isfinite(multiple):
        return "earnings"
    call.pe = multiple
    if len(past) < MIN_PE:
        return "peHistory"
    # Average rank for ties. Exclude today's observation until after scoring.
    rank = bisect_left(past, call.pe) + bisect_right(past, call.pe)
    scale = 2 * len(past)
    call.peRankPct = 100 * rank / scale
    # The rolling sample is already sorted for rank queries.
    call.peMedian = (past[(len(past) - 1) // 2] + past[len(past) // 2]) / 2
    call.valuation = "bullish" if 3 * rank < scale else "bearish" if 3 * rank > 2 * scale else "neutral"
    return "incomparable" if call.operations is None else None


def pct(start: float, end: float) -> float:
    return (end - start) / start * 100


def timeline(history: EquityHistory, benchmark: EquityHistory | None, rows: list[Filing]) -> Timeline:
    if benchmark and (benchmark.instrumentId != BENCHMARK_ID or benchmark.source != history.source):
        benchmark = None
    days = sessions(history.through.year)
    days = days[:bisect_right(days, history.through)]
    quotes = {bar.sessionDate: bar for bar in history.bars}
    spy = {bar.sessionDate: bar for bar in benchmark.bars} if benchmark else {}
    reports = financial_points(rows, history)
    calls = {}
    multiples = []
    totals = _Closes(history.bars)
    i = stock_run = spy_run = release = 0
    for j in range(bisect_left(days, history.bars[0].sessionDate), len(days)):
        day = days[j]
        if j > PE_DAYS and (old := calls.get(days[j - PE_DAYS - 1])) and old.pe is not None:
            multiples.pop(bisect_left(multiples, old.pe))
        spy_run = spy_run + 1 if day in spy else 0
        if day not in quotes:
            stock_run = 0
            continue
        close = quotes[day].close
        stock_run += 1
        # A filing with no time of day cannot be used at that day's close.
        while release < len(reports) and reports[release].available < day:
            release += 1
        call = CompositeCall(sessionDate=day, close=close, peDays=len(multiples))
        call.issue = _valuation(call, reports[release - 1] if release else None, multiples)
        if call.pe is not None:
            insort(multiples, call.pe)
        if stock_run < MIN_SESSIONS:
            call.issue = "shortHistory"
        else:
            call.trend = totals.direction(i)
            call.sma20, call.sma50 = totals.mean(i + 1, 20), totals.mean(i + 1, 50)
            call.return20Pct = pct(quotes[days[j - 20]].close, close)
            if spy_run < 21:
                call.issue = "benchmark"
            else:
                call.spy20Pct = pct(spy[days[j - 20]].close, spy[day].close)
                call.strength = vote(call.return20Pct - call.spy20Pct, RELATIVE_THRESHOLD)
        if not call.issue:
            call.direction = consensus(call.trend, call.strength, call.operations, call.valuation)
        calls[day] = call
        i += 1
    return Timeline(history, benchmark, {f.available: f for f in reports}, calls, quotes, spy, days)


def scenarios(line: Timeline) -> list[Scenario]:
    """Replace just today's close and/or trailing EPS. Do not change the historic distribution."""
    day = line.history.through
    current = line.calls[day]
    if current.issue or not current.direction:
        return []
    report = line.filings[current.financialDate]
    closes = line.history.bars[-MIN_SESSIONS:]
    lower, upper = _Closes(closes).limits(len(closes) - 1)
    reference = closes[-21].close
    past = sorted(c.pe for d in line.calendar[-PE_DAYS - 1:-1] if (c := line.calls.get(d)) and c.pe is not None)
    result = []
    for price_step in (-10, -5, 0, 5, 10):
        price = current.close * (1 + price_step / 100)
        trend = "bullish" if price > upper else "bearish" if price < lower else "neutral"
        strength = vote(pct(reference, price) - current.spy20Pct, RELATIVE_THRESHOLD)
        for eps_step in (-20, -10, 0, 10, 20):
            eps = report.eps * (1 + eps_step / 100)
            call = CompositeCall(sessionDate=day, close=price)
            issue = _valuation(call, report.model_copy(update={"eps": eps}), past)
            if issue:
                return []
            result.append(Scenario(
                priceChangePct=price_step, epsChangePct=eps_step, price=price, eps=eps,
                trend=trend, strength=strength, valuation=call.valuation, pe=call.pe, peRankPct=call.peRankPct,
                direction=consensus(trend, strength, call.operations, call.valuation),
            ))
    return result
