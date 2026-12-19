"""Preserve the first observed PJM follow-through and compare later vintages separately."""
from datetime import UTC, timedelta

from pydantic import BaseModel, Field

from .models import UtcDatetime
from .research_grid import HOUR, TIMEZONE
from .research_grid_demand import DemandWindow, _window
from .research_grid_replay import read_hours
from .research_grid_sensitivity import HourValue


class EarlyHour(BaseModel):
    hour: UtcDatetime
    firstMWh: HourValue
    latestMWh: HourValue | None
    repeated: bool


class EarlyDemand(BaseModel):
    fetchedAt: UtcDatetime
    through: UtcDatetime
    first: DemandWindow
    latest: DemandWindow | None
    rows: list[EarlyHour] = Field(min_length=3, max_length=5)
    referenceChanged: bool


def _peers(end):
    local = end.astimezone(TIMEZONE)
    for week in range(1, 5):
        t = (local - timedelta(weeks=week)).astimezone(UTC)
        for i in range(3):
            yield t - i * HOUR


class Sample(BaseModel):
    fetchedAt: UtcDatetime
    actual: list[HourValue] = Field(min_length=4, max_length=6)
    peers: list[HourValue | None] = Field(min_length=12, max_length=12)
    first: DemandWindow

    def project(self, lead, opened, now, grid):
        base = lead.observedAt
        end = base + 3 * HOUR
        if (not base <= opened < self.fetchedAt <= now or not end <= self.fetchedAt < base + 6 * HOUR
                or base + (len(self.actual) - 1) * HOUR > self.fetchedAt or self.first.hours != 3):
            return
        refs = dict(zip(_peers(end), self.peers))
        frozen = {t: {"D": v} for t, v in refs.items() if v is not None}
        rows = []
        for i, value in enumerate(self.actual):
            t = base + i * HOUR
            frozen[t] = {"D": value}
            if i:
                rows.append(EarlyHour(hour=t, firstMWh=value, latestMWh=grid.get(t, {}).get("D"),
                                      repeated=value == self.actual[i - 1]))
        if _window(frozen, end, 3) != self.first:
            return
        return EarlyDemand(fetchedAt=self.fetchedAt, through=end, rows=rows, first=self.first,
                           latest=_window(grid, end, 3),
                           referenceChanged=any(grid.get(t, {}).get("D") != v for t, v in refs.items()))


def capture(db, lead, opened, now, grid):
    base = lead.observedAt
    if lead.topic != "gridDemand" or not base + 3 * HOUR <= now < base + 6 * HOUR:
        return
    if db.execute("SELECT 1 FROM radar_grid_early WHERE event=?", (lead.key(),)).fetchone():
        return
    row = db.execute("SELECT fetched FROM radar_source WHERE source='grid'").fetchone()
    end = base + 3 * HOUR
    first = _window(grid, end, 3)
    if not row or not row[0] or not first:
        return
    actual = []
    for i in range(6):
        value = grid.get(base + i * HOUR, {}).get("D")
        if value is None:
            break
        actual.append(value)
    if len(actual) < 4:
        return
    try:
        sample = Sample(fetchedAt=row[0], actual=actual, first=first,
                        peers=[grid.get(t, {}).get("D") for t in _peers(end)])
        if sample.project(lead, opened, now, grid):
            db.execute("INSERT OR IGNORE INTO radar_grid_early VALUES(?,?)", (lead.key(), sample.model_dump_json()))
    except (TypeError, ValueError):
        return


def read(db, lead, opened, now):
    if lead.topic != "gridDemand":
        return
    row = db.execute("SELECT payload FROM radar_grid_early WHERE event=?", (lead.key(),)).fetchone()
    if row:
        try:
            return Sample.model_validate_json(row[0]).project(lead, opened, now, read_hours(db, now)[0])
        except (ValueError, TypeError, RecursionError):
            return
