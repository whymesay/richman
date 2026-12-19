"""Same-session sector context for equity positioning. Not the futures underlying or a reaction study."""
from datetime import datetime

from pydantic import BaseModel, Field

from .models import UtcDatetime
from .research_chip_market import DELAY, SOX, NDX, IndexPair, Performance, close, compare, shift
from .research_radar_calendar import cot_publication


class PositionContext(BaseModel):
    capturedAt: UtcDatetime
    fetchedAt: UtcDatetime
    scheduledAt: UtcDatetime
    first: Performance
    second: Performance


class Basis(BaseModel):
    capturedAt: UtcDatetime
    fetchedAt: UtcDatetime
    points: list[IndexPair] = Field(min_length=3, max_length=3)

    def project(self, lead, opened, now):
        days = _dates(lead, opened)
        if not days or [r.day for r in self.points] != days:
            return
        scheduled = cot_publication(days[-1])
        if (not scheduled or not scheduled <= opened <= self.capturedAt <= now
                or not close(days[-1]) + DELAY <= self.fetchedAt <= self.capturedAt):
            return
        windows = []
        for start, end in zip(self.points, self.points[1:]):
            count = next((i for i in range(1, 9) if shift(start.day, i) == end.day), None)
            if not count:
                return
            windows.append(compare(start, end, count))
        return PositionContext(capturedAt=self.capturedAt, fetchedAt=self.fetchedAt, scheduledAt=scheduled,
                               first=windows[0], second=windows[1])


def _dates(lead, opened):
    packet = lead.packet
    if (lead.topic != "positions" or not packet or packet.focus != "positionTurn" or packet.demo
            or packet.evidence_issue(opened) or packet.facts[0].source != "cftc:13874A"
            or lead.observedAt.date() != packet.facts[0].date):
        return
    return [packet.facts[13].start, packet.facts[7].date, packet.facts[0].date]


def _snapshot(db, lead, opened, now):
    from .research_radar_feeds import read_document

    dates = _dates(lead, opened)
    if not dates:
        return
    stamp = db.execute("SELECT fetched FROM radar_source WHERE source='chips'").fetchone()
    doc = read_document(db, "chips", now)
    if not stamp or not stamp[0] or not doc or not doc.tape:
        return
    points = [r for r in doc.tape.rows if r.day in dates]
    if len(points) == 3:
        return Basis(capturedAt=now, fetchedAt=stamp[0], points=points)


def capture(db, lead, opened, now):
    if db.execute("SELECT 1 FROM radar_position_context WHERE event=?", (lead.key(),)).fetchone():
        return
    try:
        data = _snapshot(db, lead, opened, now)
        if data and data.project(lead, opened, now):
            db.execute("INSERT OR IGNORE INTO radar_position_context VALUES(?,?)",
                       (lead.key(), data.model_dump_json()))
    except (ValueError, TypeError, RecursionError):
        return


def read(db, lead, opened, now):
    if lead.topic != "positions":
        return
    record = db.execute("SELECT payload FROM radar_position_context WHERE event=?", (lead.key(),)).fetchone()
    if record:
        try:
            return Basis.model_validate_json(record[0]).project(lead, opened, now)
        except (ValueError, TypeError, RecursionError):
            return


def packet_for(db, lead, opened, now, *, after=None):
    """Tool access requires the same three closes in the current tape and first archive."""
    from .research_claude import Packet
    from .research_public import PublicFact

    if lead.topic != "positions" or not lead.packet or lead.packet.focus != "positionTurn":
        return
    try:
        data = read(db, lead, opened, now)
        if not data or (after and data.fetchedAt <= after):
            return
        sample = _snapshot(db, lead, opened, now)
        current = sample and sample.project(lead, opened, now)
        if not current or current.first != data.first or current.second != data.second:
            return
        move = data.second
        facts = [PublicFact(label=label, date=move.end, start=move.start, value=value, unit="%",
                            basis="持仓变化同期收盘 · 科技板块背景 · 非标普现货或公告后表现",
                            source="Yahoo Finance", url=url)
                 for label, value, url in (("费城半导体指数区间变化", move.soxPct, SOX),
                                           ("纳斯达克 100 区间变化", move.ndxPct, NDX))]
        return Packet(subject="报告观测日之间的科技板块背景", focus="positions", facts=facts, demo=False)
    except (ValueError, TypeError, RecursionError):
        return


def recovery(db, lead, now):
    """A new study may follow a zero-use unavailable terminal only on new market evidence."""
    from .research_claude import AttemptUsage

    if lead.topic != "positions" or lead.level != "priority" or not lead.packet or lead.packet.focus != "positionTurn":
        return
    row = db.execute("""SELECT e.opened,r.id,r.started,c.result FROM radar_event e
        JOIN radar_agent_run r ON r.event=e.id AND e.call_id=r.id
        JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
        WHERE e.id=? AND e.closed IS NULL AND e.valid_until>? AND e.model_state='failed'
          AND r.mode='automatic' AND r.parent IS NULL AND r.published IS NULL
          AND c.state='claude_unavailable' AND c.actual_micros=0
          AND NOT EXISTS(SELECT 1 FROM radar_agent_log l WHERE l.report=r.id)
          AND NOT EXISTS(SELECT 1 FROM radar_agent_run other WHERE other.event=e.id AND other.id!=r.id)
        """, (lead.key(), now.isoformat())).fetchone()
    if not row:
        return
    opened, call, started, raw = row
    usage = AttemptUsage.load(raw)
    if (not usage or usage.focus != "positionTurn" or usage.model is not None
            or (usage.inputs, usage.outputs, usage.read, usage.write) != (0, 0, 0, 0)):
        return
    started = datetime.fromisoformat(started)
    packet = packet_for(db, lead, datetime.fromisoformat(opened), now, after=started)
    if packet:
        return call, started, packet
