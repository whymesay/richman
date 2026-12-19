"""Local diagnostics for overlapping PJM releases. Never edit the published series."""
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .models import UtcDatetime
from .research_grid import HOUR
from .research_grid_demand import DemandWindow, _window
from .research_grid_replay import read_hours


class Hour(BaseModel):
    at: UtcDatetime
    actual: FiniteFloat | None
    forecast: FiniteFloat | None
    repeated: bool


class Revision(BaseModel):
    observed: UtcDatetime
    hour: UtcDatetime
    series: Literal["D", "DF"]
    previous: FiniteFloat | None
    latest: FiniteFloat | None


class GridQuality(BaseModel):
    rows: list[Hour]
    changed: int
    recent: list[Revision]
    retained: DemandWindow | None


def quality(db, signal, now):
    if not signal or not now - timedelta(days=7) <= signal.through <= now:
        return
    grid, _ = read_hours(db, now)
    end = signal.through
    if "D" not in grid.get(end, {}):
        return
    rows = []
    omit = []
    for i in range(6):
        stamp = end - HOUR * i
        pair = grid.get(stamp, {})
        actual = pair.get("D")
        repeated = actual is not None and actual == grid.get(stamp - HOUR, {}).get("D")
        rows.append(Hour(at=stamp, actual=actual, forecast=pair.get("DF"), repeated=repeated))
        if repeated:
            omit.append(i)
    # Only vary the hours, never the set of valid comparison weeks.
    retained = _window(grid, end, 6, omit=omit) if 1 <= len(omit) <= 2 else None
    entries = db.execute("""
        SELECT observed,hour,series,previous,latest,count(*) OVER()
        FROM radar_grid_revision WHERE observed BETWEEN ? AND ? AND hour<=observed
          AND series IN ('D','DF') AND (previous IS NULL OR previous BETWEEN 10000 AND 300000)
          AND (latest IS NULL OR latest BETWEEN 10000 AND 300000) AND previous IS NOT latest
        ORDER BY observed DESC, hour DESC, series LIMIT 12
    """, ((now - timedelta(days=1)).isoformat(), now.isoformat())).fetchall()
    recent = [Revision(observed=r[0], hour=r[1], series=r[2], previous=r[3], latest=r[4]) for r in entries]
    return GridQuality(rows=rows[::-1], changed=entries[0][5] if entries else 0, recent=recent, retained=retained)
