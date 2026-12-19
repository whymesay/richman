"""Leave-one-week-out check over fixed, complete pre-alert PJM windows."""
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import BaseModel, Field, FiniteFloat

from .models import UtcDatetime
from .research_grid import GRID_SOURCE, HOUR, TIMEZONE
from .research_grid_demand import DemandWindow, _MEASURES, _window
from .research_grid_replay import read_hours
from .research_load_shape import LoadShape, split


class Omission(BaseModel):
    omittedThrough: UtcDatetime
    windows: list[DemandWindow]
    retained: bool


class Sensitivity(BaseModel):
    through: UtcDatetime
    fetchedAt: UtcDatetime
    shape: LoadShape | None = None
    cases: list[Omission]
    retained: int


def _ends(through):
    return [(through.astimezone(TIMEZONE) - timedelta(weeks=i)).astimezone(UTC) for i in range(5)]


HourValue = Annotated[FiniteFloat, Field(ge=10000, le=300000)]


class Inputs(BaseModel):
    fetchedAt: UtcDatetime
    values: list[HourValue] = Field(min_length=120, max_length=120)

    def project(self, lead, opened, now):
        end = lead.observedAt
        p = lead.packet
        if (not end <= self.fetchedAt <= opened <= now or not p or p.focus != "gridDemand"
                or p.demo or p.evidence_issue(opened) or p.facts[0].date != end.date() or p.facts[0].value != end.hour):
            return
        dates = _ends(end)
        grid = {date - i * HOUR: {"D": self.values[24*j+i]} for j, date in enumerate(dates) for i in range(24)}
        direction = "low" if lead.family.endswith("/low") else "high"
        for k, h in enumerate((3, 6, 24)):
            row = _window(grid, end, h)
            if (not row or row.weeks != 4 or row.direction != direction
                    or any(getattr(row, key) != p.facts[1 + k*4 + i].value
                           for i, (_, _, key) in enumerate(_MEASURES))):
                return
        cases = []
        for date in dates[1:]:
            # Remove the whole historical window, leaving all other hours untouched.
            sample = {t: data for t, data in grid.items() if not date - 24 * HOUR < t <= date}
            windows = [_window(sample, end, h) for h in (3, 6, 24)]
            if not all(w and w.weeks == 3 for w in windows):
                return
            cases.append(Omission(omittedThrough=date, windows=windows,
                                  retained=all(w.direction == direction for w in windows)))
        shape = split(dates, self.values)
        return Sensitivity(through=end, fetchedAt=self.fetchedAt, cases=cases,
                           shape=shape if shape and shape.matches(p) else None,
                           retained=sum(case.retained for case in cases))


def read(db, lead, opened, now):
    if lead.topic != "gridDemand" or not lead.packet:
        return
    row = db.execute("SELECT payload FROM radar_grid_inputs WHERE event=?", (lead.key(),)).fetchone()
    if row:
        try:
            return Inputs.model_validate_json(row[0]).project(lead, opened, now)
        except (ValueError, RecursionError):
            return


def capture(db, lead, opened, now, grid):
    if not lead.packet or lead.level != "priority" or not grid:
        return
    if db.execute("SELECT 1 FROM radar_grid_inputs WHERE event=?", (lead.key(),)).fetchone():
        return
    row = db.execute("SELECT fetched FROM radar_source WHERE source='grid'").fetchone()
    if not row or not row[0]:
        return
    try:
        fetched = datetime.fromisoformat(row[0])
        if fetched > opened:
            return
        values = [grid[t - i * HOUR]["D"] for t in _ends(lead.observedAt) for i in range(24)]
        frozen = Inputs(fetchedAt=fetched, values=values)
        if frozen.project(lead, opened, now):
            db.execute("INSERT OR IGNORE INTO radar_grid_inputs VALUES(?,?)", (lead.key(), frozen.model_dump_json()))
    except (ValueError, KeyError, TypeError):
        return


def packet_for(db, lead, now):
    from .research_claude import Packet
    from .research_public import PublicFact
    opened = db.execute("SELECT opened FROM radar_event WHERE id=?", (lead.key(),)).fetchone()
    if not opened or not (s := read(db, lead, datetime.fromisoformat(opened[0]), now)):
        return
    pairs = [("全部窗口保留原偏离方向和强度门槛", s.retained)]
    for i, hours in enumerate((3, 6, 24)):
        count = sum(c.windows[i].direction != "flat" and c.windows[i].direction ==
                    ("low" if lead.family.endswith("/low") else "high") for c in s.cases)
        pairs.append((f"{hours} 小时仍同向达标", count))
    facts = [PublicFact(label=label, value=n, date=s.through.date(), source="eia930:PJM", url=GRID_SOURCE,
                        unit="次", basis="四次各排除一个完整对照周，重算中位数、波动门槛与小时一致性")
             for label, n in pairs]
    return Packet(subject="PJM 历史同期敏感性 · 非独立样本，不能解释为概率", focus="gridDemand",
                  facts=facts, demo=False)
