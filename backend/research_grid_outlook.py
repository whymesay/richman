"""Published day-ahead PJM forecasts, isolated from observations and model packets."""
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from .models import UtcDatetime
from .research_grid import Grid, HOUR, TIMEZONE

# Three-hour non-overlapping blocks, identified by the UTC hour ending the block.
SPAN = 3 * HOUR


class Outlook(BaseModel):
    capturedAt: UtcDatetime
    endAt: UtcDatetime
    forecastMWh: FiniteFloat = Field(ge=30_000, le=900_000)
    usualForecastMWh: FiniteFloat = Field(ge=30_000, le=900_000)
    usualDemandMWh: FiniteFloat = Field(ge=30_000, le=900_000)
    weeks: int = Field(ge=3, le=4)
    changePct: FiniteFloat
    thresholdPct: FiniteFloat = Field(ge=10)
    alignedHours: int = Field(ge=0, le=3)
    direction: Literal["low", "high", "flat"]

    @model_validator(mode="after")
    def valid_window(self):
        if (self.endAt != self.endAt.replace(minute=0, second=0, microsecond=0) or self.endAt.hour % 3
                or not self.capturedAt < self.endAt - SPAN <= self.capturedAt + 24 * HOUR
                or self.changePct != pct(self.forecastMWh, self.usualForecastMWh)
                or self.direction != classify(self.changePct, self.thresholdPct, self.alignedHours)):
            raise ValueError("invalid_outlook")
        return self

    def family(self):
        day = (self.endAt - SPAN).astimezone(TIMEZONE).date()
        return f"gridAhead/{day}"


def pct(value, base):
    return round((value / base - 1) * 100, 3)


def classify(change, threshold, aligned):
    if abs(change) < threshold or aligned != 3:
        return "flat"
    return "high" if change > 0 else "low"


def block(end):
    return [end - n * HOUR for n in (2, 1, 0)]


def outlooks(grid: Grid, captured: datetime) -> list[Outlook]:
    """Never substitute a future actual, missing comparison or mismatched DST hour."""
    captured = captured.astimezone(UTC)
    rows = []
    floor = captured.replace(minute=0, second=0, microsecond=0)
    for offset in range(1, 25):
        end = floor + offset * HOUR + SPAN
        if end.hour % 3:
            continue
        hours = block(end)
        if any("DF" not in grid.get(t, {}) or "D" in grid[t] for t in hours):
            continue
        forecasts = [grid[t]["DF"] for t in hours]
        peers, actuals = [], []
        for i in range(1, 5):
            local = end.astimezone(TIMEZONE) - timedelta(weeks=i)
            prior = block(local.astimezone(UTC))
            if any(t >= captured or not {"DF", "D"} <= grid.get(t, {}).keys()
                   or t.astimezone(TIMEZONE).replace(tzinfo=None) !=
                   target.astimezone(TIMEZONE).replace(tzinfo=None) - timedelta(weeks=i)
                   for t, target in zip(prior, hours)):
                continue
            peers.append([grid[t]["DF"] for t in prior])
            actuals.append(sum(grid[t]["D"] for t in prior))
        if len(peers) < 3:
            continue
        totals = [sum(row) for row in peers]
        base = median(totals)
        change = pct(sum(forecasts), base)
        threshold = max(10., round(4.4478 * median(abs(pct(n, base)) for n in totals), 3))
        sign = 1 if change > 0 else -1
        aligned = sum(sign * pct(f, median(p)) >= 5 for f, p in zip(forecasts, zip(*peers)))
        rows.append(Outlook(capturedAt=captured, endAt=end, forecastMWh=sum(forecasts),
                            usualForecastMWh=base, usualDemandMWh=median(actuals), weeks=len(peers),
                            changePct=change, thresholdPct=threshold, alignedHours=aligned,
                            direction=classify(change, threshold, aligned)))
    return rows


def available(rows, now):
    return [r for r in rows if r.capturedAt <= now < r.endAt - SPAN]
