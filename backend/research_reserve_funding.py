"""Freeze SOFR and IORB at the two exact Wednesday endpoints of a reserve move."""
from datetime import timedelta

from pydantic import BaseModel

from .models import UtcDatetime
from .research_funding import IORB, SOFR, Pair
from .research_public import PublicFact
from .research_reserves import valid_reserves


class ReserveFunding(BaseModel):
    capturedAt: UtcDatetime
    start: Pair
    end: Pair


def week(lead):
    if (lead.topic != "reserves" or not lead.packet or lead.packet.demo or lead.packet.focus != "reserves"
            or not valid_reserves(lead.packet.facts)):
        return
    day = lead.observedAt.date()
    if day.weekday() == 2 and lead.packet.facts[0].date == day:
        return day - timedelta(days=7), day


def capture(db, lead, opened, study, now):
    days = week(lead)
    if not days or not lead.observedAt <= opened <= now or not study or study.points[-1].day >= now.date():
        return
    rows = {p.day: p for p in study.points}
    if all(d in rows for d in days):
        point = ReserveFunding(capturedAt=now, start=rows[days[0]], end=rows[days[1]])
        db.execute("INSERT OR IGNORE INTO radar_reserve_funding VALUES(?,?)", (lead.key(), point.model_dump_json()))


def read(db, lead, opened, now):
    if not (days := week(lead)):
        return
    row = db.execute("SELECT payload FROM radar_reserve_funding WHERE event=?", (lead.key(),)).fetchone()
    if row:
        try:
            data = ReserveFunding.model_validate_json(row[0])
            if (lead.observedAt <= opened <= data.capturedAt <= now and data.end.day < data.capturedAt.date()
                    and days == (data.start.day, data.end.day)):
                return data
        except (ValueError, RecursionError):
            return


def packet_for(data):
    from .research_claude import Packet
    a, b = data.start, data.end
    rows = [PublicFact(label=label, date=b.day, start=a.day, value=round(change, 4), unit="bp",
                       source=source, url=url, basis="准备金对应的两个周三 · 同日配对")
            for label, change, source, url in (
                ("担保隔夜融资利率变化", (b.sofr - a.sofr)*100, "nyfed:SOFR", SOFR),
                ("准备金余额利率变化", (b.iorb - a.iorb)*100, "board:IORB", IORB),
                ("隔夜融资利差变化", b.spreadBp - a.spreadBp, "spread:SOFR-IORB", SOFR))]
    rows.extend(PublicFact(label="隔夜融资利差", date=p.day, value=p.spreadBp, unit="bp",
                           source="spread:SOFR-IORB", url=SOFR, basis="周三 SOFR 减 IORB") for p in (a, b))
    return Packet(subject="准备金周变化同期的融资成本与利差", focus="funding", facts=rows, demo=False)
