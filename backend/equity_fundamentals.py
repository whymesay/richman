"""Reconstruct public financial inputs on the disclosure clock, without backdating revisions."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from math import prod
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .company_financials import Filing
from .company_rolling import RollingTerm, rolling_years
from .company_study import comparable
from .equity_history import EquityHistory
from .market import NEW_YORK


class EarningsTerm(BaseModel):
    period: Literal["quarter", "annual", "ytd"]
    end: date
    filed: date
    reference: str
    url: str | None
    subtract: bool
    reportedEps: FiniteFloat | None
    splitDivisor: FiniteFloat | None


class Fundamentals(BaseModel):
    end: date
    filed: date
    available: date
    reference: str
    url: str | None
    growthPct: FiniteFloat | None = None
    marginChangePp: FiniteFloat | None = None
    operatingChange: FiniteFloat | None = None
    cashChange: FiniteFloat | None = None
    eps: FiniteFloat | None = None
    terms: list[EarningsTerm]
    priorUrls: list[str]


def _eps_term(term: RollingTerm, rows: list[Filing], first: date,
              splits: list[tuple[date, float]]) -> EarningsTerm:
    # A comparative column is in the units of its containing 10-Q, not
    # necessarily the units in which the prior year's EPS first appeared.
    period = "annual" if term.period == "annual" else "quarter"
    source = next((r for r in rows if r.reference == term.reference and r.period == period and r.end == term.end), None)
    value = divisor = None
    if source:
        column = source.secCash or source.secYtd
        value = source.cumulativeEps if term.period == "ytd" and column else source.eps
        latest = max(r.end for r in rows if r.reference == term.reference)
        # The disclosure may already reflect an action after the period
        # ended but before filing. Withhold, rather than guess its basis.
        if term.available >= first and not any(latest < d <= term.available for d, _ in splits):
            divisor = prod(ratio for d, ratio in splits if d > term.available)
            if not 1e-10 <= divisor <= 1e10:
                divisor = None
    return EarningsTerm(period=term.period, end=term.end, filed=term.available, reference=term.reference,
                        url=term.url, subtract=term.subtract, reportedEps=value, splitDivisor=divisor)


def _point(rows: list[Filing], day: date, first: date, splits: list[tuple[date, float]]) -> Fundamentals:
    current = rows[0]
    point = Fundamentals(end=current.end, filed=current.filed, available=day,
                         reference=current.reference, url=current.url, terms=[], priorUrls=[])
    matching = [r for r in rows if current.source == "demo" or r.url == current.url]
    prior = comparable(matching, current)
    if not prior:
        return point
    pair = rolling_years(rows, current, prior)
    if not pair:
        return point
    metrics, proof = pair
    point.growthPct = metrics.growthPct
    point.marginChangePp = metrics.marginChangePp
    point.operatingChange = metrics.operatingChange
    point.cashChange = metrics.cashChange
    point.terms = [_eps_term(t, rows, first, splits) for t in proof.current.terms]
    point.priorUrls = list(dict.fromkeys(t.url for t in proof.prior.terms if t.url))
    # Annual EPS + latest YTD EPS - same YTD one year ago is an estimate:
    # standalone diluted share counts and published EPS are rounded.
    if all(t.reportedEps is not None and t.splitDivisor is not None for t in point.terms):
        total = sum(Decimal(str(t.reportedEps)) / Decimal(str(t.splitDivisor)) *
                    (-1 if t.subtract else 1) for t in point.terms)
        point.eps = float(total)
    return point


def financial_points(rows: list[Filing], history: EquityHistory) -> list[Fundamentals]:
    """The first import reconstructs a document as filed. Later local corrections
    to the same accession only take effect after their own observation day.
    A newly extracted field from an otherwise identical document is not a restatement.
    """
    demo = history.source == "demo"
    updates = defaultdict(dict)
    newest = {}
    for row in rows:  # archive order: observed, rowid
        if (row.source != ("demo" if demo else "sec") or not row.filedKnown
                or not demo and (not row.url or not row.start)):
            continue
        key = row.reference, row.period, row.start, row.end
        day = row.filed
        if old := newest.get(key):
            prior_day, prior = old
            if prior.model_copy(update={"observed": row.observed}) == row:
                continue
            if (prior.cumulativeEps is None and row.cumulativeEps is not None and
                    prior.model_copy(update={"observed": row.observed, "cumulativeEps": row.cumulativeEps}) == row):
                day = prior_day
            elif row.observed:
                day = max(prior_day, day, row.observed.astimezone(NEW_YORK).date())
            else:
                continue
        newest[key] = day, row
        updates[day][key] = row

    first = history.bars[0].sessionDate
    splits = [(bar.sessionDate, bar.split) for bar in history.bars if bar.split]
    points = []
    known = {}
    for day, changes in sorted(updates.items()):
        if day >= history.through:
            break
        known.update(changes)
        # An accession's older comparative columns cannot act as new reports.
        # Sorting by end first also keeps an amendment to an old period from
        # displacing a newer period. Recalculate at every revision boundary.
        ordered = sorted(known.values(), key=lambda r: (
            r.end, r.period == "annual", r.filed, r.reference,
        ), reverse=True)
        if (ordered[0].filed - ordered[0].end).days > 150:
            continue
        point = _point(ordered, day, first, splits)
        if points and points[-1].model_copy(update={"available": day}) == point:
            continue
        points.append(point)
    return points
