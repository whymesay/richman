"""Local vs rest-of-PJM demand. Require persistent divergence, never infer facility load."""
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .models import UtcDatetime
from .research_grid import HOUR
from .research_grid_replay import PairedLoad, RegionalCheck, read_hours, regional_check

FRESH = timedelta(hours=24)


class SplitWindow(BaseModel):
    through: UtcDatetime
    domPct: FiniteFloat
    restPct: FiniteFloat
    spreadPp: FiniteFloat
    weeks: int


class RegionalSignal(BaseModel):
    paired: PairedLoad
    through: UtcDatetime
    checkedAt: UtcDatetime
    latestGrid: UtcDatetime
    latestRegion: UtcDatetime
    state: Literal["stale", "flat", "low", "high"]
    six: SplitWindow
    first: SplitWindow
    second: SplitWindow
    domMWh: FiniteFloat
    restMWh: FiniteFloat


def _summary(item: RegionalCheck):
    return SplitWindow(through=item.at, domPct=item.domPct, restPct=item.restPct,
                       spreadPp=item.spreadPp, weeks=item.weeks)


def divergence(grid, dom, through, now):
    if through > now:
        return
    six = regional_check(grid, dom, through, "high")
    first = regional_check(grid, dom, through - 3 * HOUR, "high", hours=3)
    second = regional_check(grid, dom, through, "high", hours=3)
    if not six or not first or not second:
        return
    sign = 1 if six.domPct > 0 else -1
    separate = (abs(six.domPct) >= 8 and sign * six.spreadPp >= 8 and abs(six.restPct) < 5
                and all(sign * p.domPct >= 5 and sign * p.spreadPp >= 5 for p in (first, second)))
    direction = ("high" if sign > 0 else "low") if separate else "flat"
    return RegionalSignal(through=through, paired=six.paired, checkedAt=now, latestGrid=through, latestRegion=through,
                          state="stale" if now - through >= FRESH else direction, six=_summary(six),
                          first=_summary(first), second=_summary(second), domMWh=six.domMWh, restMWh=six.restMWh)


def monitor(grid, dom, now):
    total = max((t for t, row in grid.items() if t <= now and "D" in row), default=None)
    area = max((t for t in dom if t <= now), default=None)
    if total and area:
        # Never search backwards through holes for a convenient hour.
        result = divergence(grid, dom, min(total, area), now)
        if result:
            result.latestGrid, result.latestRegion = total, area
            return result


def regional_signal(db, now):
    # Older read-only public archives predate the hourly cache.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='radar_hours'").fetchone():
        return
    if not db.execute("SELECT 1 FROM radar_hours WHERE dominion IS NOT NULL LIMIT 1").fetchone():
        return
    return monitor(*read_hours(db, now), now)
