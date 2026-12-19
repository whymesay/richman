"""Deterministic comparisons over the exact public rows available in a session."""

from math import isfinite
from statistics import median
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .research_public import PublicFact


def metric(fact):
    return fact.source, fact.label, fact.unit, fact.basis


def observation_key(topic: str, fact: PublicFact):
    """Identify one published observation, keeping different vintages and spans apart."""
    from .research_public import treasury_url
    label = fact.label
    if (fact.source == "treasury" and fact.unit == "%" and fact.basis == "名义平价收益率"
            and not fact.start and not fact.filed and fact.url == treasury_url(fact.date.year)
            and (topic, label) in (("curve", "美国10 年期国债收益率"), ("realRates", "10 年期名义收益率"))):
        topic, label = "curve", "美国10 年期国债收益率"
    return topic, fact.source, label, fact.unit, fact.basis, fact.start, fact.date, fact.value, fact.filed, fact.url


def comparable(a: PublicFact, b: PublicFact):
    if metric(a) != metric(b) or bool(a.start) != bool(b.start):
        return False
    if not a.start:
        return True
    # Permit month/calendar differences, never a quarter versus a cumulative half year.
    span, other = (a.date - a.start).days, (b.date - b.start).days
    # The real-rate projection counts consecutive paired Treasury observations.
    # Holidays can change elapsed calendar days without changing that count.
    if a.unit == "bp" and a.basis.startswith(("近 5 个配对间隔 · ", "近 20 个配对间隔 · ")):
        from .research_real_rates import BASIS, LABELS, SOURCES
        n = 5 if a.basis.startswith("近 5 ") else 20
        if any(a.source == source and a.label == label + "变化" and a.basis == f"近 {n} 个配对间隔 · {basis}"
               for source, label, basis in zip(SOURCES, LABELS, BASIS)):
            return all(n <= size <= n * 5 for size in (span, other))
    tolerance = 0 if min(span, other) < 25 else 3 if min(span, other) < 75 else 7
    return min(span, other) >= 0 and abs(span - other) <= tolerance


class Companion(BaseModel):
    ref: str
    baseline: PublicFact
    current: PublicFact | None = None


def companions(trace, watch):
    """Only compared facts from the same time and disclosure, never inferred from prose."""
    if not trace or not watch:
        return ()
    cited = set(trace.comparison.refs)
    rows = [row for row in trace.evidence
            if row.ref in cited and row.topic == watch.topic
            and row.fact.date == watch.fact.date and row.fact.filed == watch.fact.filed
            and not comparable(row.fact, watch.fact)]
    return tuple(row for row in rows if sum(comparable(row.fact, r.fact) for r in rows) == 1)[:3]


def aligned_companions(rows, anchor, point, facts):
    # Reuse the same snapshot as the primary. A revision of the checkpoint or a
    # different filing must never silently enter an existing observation.
    expected = [f for f in facts if point and f.date == point.date and comparable(f, anchor)]
    safe = (point and anchor.date < point.date and expected == [point]
            and bool(point.filed) == bool(anchor.filed))
    result = []
    for row in rows:
        baseline = row.fact
        matches = [f for f in facts if f.date == point.date and f.filed == point.filed
                   and comparable(f, baseline)] if safe else []
        result.append(Companion(ref=row.ref, baseline=baseline, current=matches[0] if len(matches) == 1 else None))
    return result


def history(anchor, facts, limit=10):
    by_date = {anchor.date: anchor}
    for fact in facts:
        if fact.date <= anchor.date and comparable(anchor, fact):
            if fact.date in by_date and fact != by_date[fact.date]:
                # Never choose between two revisions with no publication ordering.
                return []
            by_date[fact.date] = fact
    return [by_date[d] for d in sorted(by_date, reverse=True)[:limit]]


class SeriesComparison(BaseModel):
    change: FiniteFloat
    changeUnit: str
    priorMedian: FiniteFloat
    priorLow: FiniteFloat
    priorHigh: FiniteFloat
    sample: int
    position: Literal["above", "below", "within", "short"]


def compare(rows: list[PublicFact]) -> SeriesComparison | None:
    if len(rows) < 2 or history(rows[0], rows, len(rows)) != rows:
        return None
    latest = rows[0]
    values = [f.value for f in rows[1:]]
    delta = latest.value - values[0]
    center = median(values)
    if not isfinite(delta) or not isfinite(center):
        return None
    low, high = min(values), max(values)
    position = ("short" if len(values) < 3 else "above" if latest.value > high else
                "below" if latest.value < low else "within")
    return SeriesComparison(change=delta, changeUnit="个百分点" if latest.unit == "%" else latest.unit,
                            priorMedian=center, priorLow=low, priorHigh=high,
                            sample=len(values), position=position)
