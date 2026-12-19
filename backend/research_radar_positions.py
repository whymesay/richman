"""Keep the first matching three-report TFF sequence with its original warning."""
from pydantic import BaseModel, model_validator

from .models import UtcDatetime
from .research_cftc import CONTRACTS, FuturesSeries, PositionPoint, adjacent_reports
from .research_public import _position_facts
from .research_radar_signals import position_driver


def comparison_text(label, before, change):
    return f"{label} 前期变化 {before:+,.0f} 张，下一期变化 {change:+,.0f} 张。"


class PositionReview(BaseModel):
    capturedAt: UtcDatetime
    contractCode: str
    before: PositionPoint
    initial: PositionPoint
    subsequent: PositionPoint

    @model_validator(mode="after")
    def validate_observations(self):
        if (self.contractCode not in CONTRACTS or self.subsequent.date > self.capturedAt.date()
                or not adjacent_reports(self.before.date, self.initial.date)
                or not adjacent_reports(self.initial.date, self.subsequent.date)
                or not all(p.sides for p in (self.before, self.initial, self.subsequent))):
            raise ValueError("invalid_position_window")
        return self

    def matches(self, lead):
        source = "cftc:" + self.contractCode
        driver = position_driver(lead.packet.facts) if lead.packet and lead.topic == "positions" else None
        if not driver or driver[2].source != source:
            return False
        old = FuturesSeries(contractCode=self.contractCode, name=CONTRACTS[self.contractCode][1],
                            observations=[self.before, self.initial])
        return _position_facts([old]) == [f for f in lead.packet.facts if f.source == source and f.date == self.initial.date]

    def confirms(self, check):
        first = self.initial.leveraged - self.before.leveraged
        change = self.subsequent.leveraged - self.initial.leveraged
        outcome = "support" if first * change > 0 else "challenge" if first * change < 0 else "mixed"
        return (check.through.date() == self.subsequent.date and check.outcome == outcome
                and check.text == comparison_text(CONTRACTS[self.contractCode][1], first, change))

    def summary(self):
        a, b = self.initial, self.subsequent
        long = b.sides.leveragedLong - a.sides.leveragedLong
        short = b.sides.leveragedShort - a.sides.leveragedShort
        return (f"{a.date} 至 {b.date}，杠杆资金多头 {long:+,} 张、空头 {short:+,} 张，"
                f"净仓 {long-short:+,} 张。资管净仓 {b.managers-a.managers:+,} 张。")


def capture(db, key, lead, data, now):
    if not lead.packet or not data.positions or data.historicalImport or data.historicalExtract:
        return
    if db.execute("SELECT 1 FROM radar_position_review WHERE event=?", (key,)).fetchone():
        return
    driver = position_driver(lead.packet.facts)
    if not driver:
        return
    move = driver[2]
    series = next((s for s in data.positions if "cftc:" + s.contractCode == move.source), None)
    if not series:
        return
    points = series.observations
    i = next((i for i, p in enumerate(points) if p.date == move.date), None)
    if not i or i + 1 >= len(points):
        return
    try:
        view = PositionReview(capturedAt=now, contractCode=series.contractCode, before=points[i-1],
                              initial=points[i], subsequent=points[i+1])
    except ValueError:
        return
    if view.matches(lead):
        db.execute("INSERT OR IGNORE INTO radar_position_review(event,payload) VALUES(?,?)",
                   (key, view.model_dump_json()))


def read_review(db, event, now):
    row = db.execute("SELECT payload FROM radar_position_review WHERE event=?", (event.id,)).fetchone()
    if row:
        try:
            view = PositionReview.model_validate_json(row[0])
        except (ValueError, RecursionError):
            return None
        check = next((c for c in event.checks if c.kind == "capital"), None)
        if (check and view.confirms(check) and check.recordedAt <= now
                and view.capturedAt <= now and view.matches(event.lead)):
            return view
    return None
