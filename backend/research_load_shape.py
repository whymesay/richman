"""Split a frozen PJM day into non-overlapping 18h and 6h blocks."""
from datetime import UTC, timedelta
from statistics import median
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from .models import UtcDatetime
from .research_grid import GRID_SOURCE, HOUR, TIMEZONE

TOPIC = "pjmShape"


class Blocks(BaseModel):
    through: UtcDatetime
    earlierMWh: FiniteFloat = Field(ge=180000, le=5400000)
    lastMWh: FiniteFloat = Field(ge=60000, le=1800000)

    def ratio(self):
        # Using means per hour makes the two unequal blocks comparable.
        return 3 * self.lastMWh / self.earlierMWh


def _estimate(rows):
    current, *weeks = rows
    ratios = [v.ratio() for v in weeks]
    actual = current.ratio()
    baseline = median(ratios)
    earlier = 100 * (current.earlierMWh / median(w.earlierMWh for w in weeks) - 1)
    last = 100 * (current.lastMWh / median(w.lastMWh for w in weeks) - 1)
    gap = 100 * (actual / baseline - 1)
    position = "above" if actual > max(ratios) else "below" if actual < min(ratios) else "within"
    return dict(earlierPct=round(earlier, 3), lastPct=round(last, 3), shapePct=round(gap, 3),
                referenceMWh=round(current.earlierMWh * baseline / 3, 3), position=position)


class LoadShape(BaseModel):
    windows: list[Blocks] = Field(min_length=5, max_length=5)
    earlierPct: FiniteFloat
    lastPct: FiniteFloat
    shapePct: FiniteFloat
    referenceMWh: FiniteFloat
    position: Literal["above", "within", "below"]

    @model_validator(mode="after")
    def verify(self):
        through = self.windows[0].through
        local = through.astimezone(TIMEZONE)
        if through.minute or through.second or through.microsecond:
            raise ValueError("shape_hour")
        for i, row in enumerate(self.windows):
            offset = timedelta(weeks=i)
            if (row.through != (local - offset).astimezone(UTC)
                    or any((row.through - h * HOUR).astimezone(TIMEZONE).replace(tzinfo=None)
                           != (through - h * HOUR).astimezone(TIMEZONE).replace(tzinfo=None) - offset
                           for h in range(24))):
                raise ValueError("shape_window")
        if any(getattr(self, key) != value for key, value in _estimate(self.windows).items()):
            raise ValueError("shape_math")
        return self

    def matches(self, packet):
        if not packet or packet.focus != "gridDemand" or len(packet.facts) < 13:
            return False
        rows = packet.facts
        current, *weeks = self.windows
        return (rows[0].date == current.through.date() and rows[0].value == current.through.hour
                and rows[5].value == current.lastMWh
                and rows[6].value == median(r.lastMWh for r in weeks) and rows[7].value == self.lastPct
                and rows[9].value == current.earlierMWh + current.lastMWh
                and rows[10].value == median(r.earlierMWh + r.lastMWh for r in weeks)
                and rows[8].value == rows[12].value == 4)

    def facts(self):
        from .research_public import PublicFact
        day = self.windows[0].through.date()
        return [PublicFact(label=label, value=value, unit=unit, date=day, source="eia930:PJM",
                           url=GRID_SOURCE, basis="原日拆分，前四周纽约同一时段，未经气温调整")
                for label, value, unit in (
                    ("前十八小时电量相对同期中位数变化", self.earlierPct, "%"),
                    ("按前段电量和历史时段比率试算末六小时电量", self.referenceMWh, "MWh"),
                    ("末六小时实测相对试算值变化", self.shapePct, "%"),
                )]


def split(dates, values):
    # Skip repeated consecutive readings. They can be provisional carry-forwards.
    rows = []
    for i, end in enumerate(dates):
        block = values[24*i:24*(i+1)]
        if len(block) != 24 or any(a == b for a, b in zip(block, block[1:])):
            return
        rows.append(Blocks(through=end, earlierMWh=sum(block[6:]), lastMWh=sum(block[:6])))
    if len(rows) != 5:
        return
    return LoadShape(windows=rows, **_estimate(rows))
