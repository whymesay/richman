"""Original PJM D/DF pairs. Missing hours never enter either side of the percentage."""
from datetime import datetime

from pydantic import BaseModel, Field, FiniteFloat

from .models import UtcDatetime
from .research_grid import GRID_SOURCE, HOUR, hour_aligned, required_hours
from .research_grid_sensitivity import HourValue


class ForecastBounds(BaseModel):
    highMax: int
    lowMax: int
    required: int
    neutralMWh: FiniteFloat


def bounds(actual, forecast):
    # Missing hours can add at most one vote each. Totals and history can only tighten the rule.
    def ceiling(sign):
        return sum(f is None or hour_aligned(d, f, sign) for d, f in zip(actual, forecast, strict=True))

    return ForecastBounds(highMax=ceiling(1), lowMax=ceiling(-1), required=required_hours(len(actual)),
                          neutralMWh=sum(actual) - sum(f for f in forecast if f is not None))


class PartialForecast(BaseModel):
    bounds: ForecastBounds
    through: UtcDatetime
    fetchedAt: UtcDatetime
    matched: int
    missing: list[UtcDatetime]
    demandMWh: FiniteFloat
    forecastMWh: FiniteFloat
    deviationPct: FiniteFloat


class Inputs(BaseModel):
    fetchedAt: UtcDatetime
    actual: list[HourValue] = Field(min_length=6, max_length=6)
    forecast: list[HourValue | None] = Field(min_length=6, max_length=6)

    def project(self, lead, opened, now):
        p, end = lead.packet, lead.observedAt
        if (not p or p.focus != "gridDemand" or p.demo or not end <= self.fetchedAt <= opened <= now
                or p.evidence_issue(opened) or p.facts[0].date != end.date() or p.facts[0].value != end.hour
                or sum(self.actual) != p.facts[5].value or sum(self.actual[:3]) != p.facts[1].value):
            return None
        pairs = [(a, f) for a, f in zip(self.actual, self.forecast) if f is not None]
        if not 0 < len(pairs) < 6:
            return None
        actual = sum(a for a, _ in pairs)
        forecast = sum(f for _, f in pairs)
        return PartialForecast(
            through=end, fetchedAt=self.fetchedAt, matched=len(pairs), bounds=bounds(self.actual, self.forecast),
            missing=sorted(end-i*HOUR for i, v in enumerate(self.forecast) if v is None),
            demandMWh=actual, forecastMWh=forecast, deviationPct=round(100*(actual/forecast - 1), 4))


def capture(db, lead, opened, now, grid):
    if lead.topic != "gridDemand" or not lead.packet or lead.level != "priority":
        return
    if db.execute("SELECT 1 FROM radar_grid_pairs WHERE event=?", (lead.key(),)).fetchone():
        return
    row = db.execute("SELECT fetched FROM radar_source WHERE source='grid'").fetchone()
    if not row or not row[0]:
        return
    try:
        hours = [grid[lead.observedAt - i * HOUR] for i in range(6)]
        values = Inputs(fetchedAt=row[0], actual=[h["D"] for h in hours], forecast=[h.get("DF") for h in hours])
        if values.project(lead, opened, now):
            db.execute("INSERT OR IGNORE INTO radar_grid_pairs VALUES(?,?)", (lead.key(), values.model_dump_json()))
    except (KeyError, ValueError, TypeError, RecursionError):
        return


def read(db, lead, opened, now):
    if not lead.packet or lead.topic != "gridDemand":
        return None
    row = db.execute("SELECT payload FROM radar_grid_pairs WHERE event=?", (lead.key(),)).fetchone()
    if row:
        try:
            return Inputs.model_validate_json(row[0]).project(lead, opened, now)
        except (ValueError, TypeError, RecursionError):
            return None


def packet_for(db, lead, now, *, limits=False):
    from .research_claude import Packet
    from .research_public import PublicFact

    row = db.execute("SELECT opened FROM radar_event WHERE id=?", (lead.key(),)).fetchone()
    if not row or not (p := read(db, lead, datetime.fromisoformat(row[0]), now)):
        return None
    if limits:
        b = p.bounds
        counts = (("原窗口缺预测", len(p.missing)), ("偏高小时数上限", b.highMax),
                  ("偏低小时数上限", b.lowMax), ("同向至少需要", b.required))
        rows = [PublicFact(label=label, unit="小时", value=value, date=p.through.date(), source="eia930:PJM",
                           url=GRID_SOURCE, basis="原六小时，缺失项分别全按高或低计，单小时偏差绝对值至少百分之二")
                for label, value in counts]
        return Packet(subject="PJM 原预测缺口 · 小时一致性上限，只可排除方向", focus="gridDemand",
                      demo=False, facts=rows)
    items = (("配对小时数", p.matched, "小时"), ("配对实测", p.demandMWh, "MWh"),
             ("配对日前预测", p.forecastMWh, "MWh"), ("配对偏差", p.deviationPct, "%"))
    facts = [PublicFact(label=label, unit=unit, value=value, date=p.through.date(), source="eia930:PJM",
                        url=GRID_SOURCE, basis=f"原六小时中可配对的 {p.matched} 小时，不含预测缺口")
             for label, value, unit in items]
    return Packet(subject="PJM 原窗口部分小时 · 不能外推整段", focus="gridDemand", demo=False, facts=facts)
