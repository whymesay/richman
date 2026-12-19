"""FRED monthly levels for local comparisons. Never combine vintages to compute growth."""

from datetime import date
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from .research_public import PublicFact
    from .research_sources import MacroPoint


class MonthlyLevel(BaseModel):
    month: date
    cpi: float | None = Field(gt=0, lt=100000, allow_inf_nan=False)
    unemployment: float | None = Field(ge=0, le=100, allow_inf_nan=False)


class InflationWindow(BaseModel):
    baseline: MonthlyLevel
    observations: list[MonthlyLevel]
    status: Literal["waiting", "complete", "missing"]


def distance(end: date, start: date) -> int:
    return (end.year - start.year) * 12 + end.month - start.month


def calendar_months(columns: dict[str, list["MacroPoint"]]) -> list[MonthlyLevel]:
    cpi = {p.date: p.value for p in columns["CPIAUCSL"]}
    jobs = {p.date: p.value for p in columns["UNRATE"]}
    first, last = min(cpi.keys() | jobs.keys()), max(cpi.keys() | jobs.keys())
    points = []
    for lag in range(min(distance(last, first), 36), -1, -1):
        year, month = divmod(last.year * 12 + last.month - 1 - lag, 12)
        day = date(year, month + 1, 1)
        points.append(MonthlyLevel(month=day, cpi=cpi.get(day), unemployment=jobs.get(day)))
    return points


def verified_months(history: list[MonthlyLevel] | None, facts: list["PublicFact"], cutoff: date):
    if (not history or len(history) > 37 or history[-1].month >= cutoff.replace(day=1)
            or any(p.month.day != 1 or distance(p.month, history[0].month) != i for i, p in enumerate(history))):
        return None
    # Prove the series used for follow-up agree with the compact public packet.
    by_day = {p.month: p for p in history}
    for source, field in (("fred:CPIAUCSL", "cpi"), ("fred:UNRATE", "unemployment")):
        points = [p for p in history if getattr(p, field) is not None]
        rows = [f for f in facts if f.source == source]
        if not points or len([f for f in rows if not f.start]) != 1:
            return None
        last = points[-1]
        value = getattr(last, field)
        for fact in rows:
            if fact.date != last.month:
                return None
            if fact.start:
                previous = getattr(by_day.get(fact.start), field, None)
                if previous is None or distance(last.month, fact.start) not in (1, 3, 12):
                    return None
                expected = round((value / previous - 1) * 100 if field == "cpi" else value - previous, 4)
            else:
                expected = value
            if expected != fact.value:
                return None
    return history


def inflation_window(archive: list["PublicFact"], history: list[MonthlyLevel] | None) -> InflationWindow | None:
    """Freeze the original month, then examine the next three consecutive reference months."""
    levels = [f for f in archive if not f.start and f.source in ("fred:CPIAUCSL", "fred:UNRATE")]
    by_source = {f.source: f.value for f in levels}
    if len(levels) != 2 or len(by_source) != 2 or levels[0].date != levels[1].date:
        return None
    try:
        anchor = MonthlyLevel(month=levels[0].date, cpi=by_source["fred:CPIAUCSL"], unemployment=by_source["fred:UNRATE"])
    except ValueError:
        return None
    observations = []
    state = "missing"
    for row in history or []:
        if row.month < anchor.month:
            continue
        if distance(row.month, anchor.month) != len(observations):
            state = "missing"
            break
        if row.cpi is None or row.unemployment is None:
            state = "waiting" if observations and row == history[-1] else "missing"
            break
        observations.append(row)
        if len(observations) == 4:
            state = "complete"
            break
        state = "waiting"
    return InflationWindow(baseline=anchor, observations=observations, status=state)
