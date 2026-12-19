"""Align raw US Treasury real yields with the exact sessions of a semiconductor divergence."""
from datetime import date, timedelta

from pydantic import BaseModel, Field, FiniteFloat

from .models import UtcDatetime
from .research_chip_market import DELAY, IndexPair, close, compare, shift
from .research_chip_signal import valid
from .research_real_rates import paired_history
from .research_public import tips_url


class RatePoint(BaseModel):
    day: date
    real: FiniteFloat = Field(ge=-20, le=100)


class RateBasis(BaseModel):
    capturedAt: UtcDatetime
    week: RatePoint
    previous: RatePoint
    end: RatePoint
    due: date
    weekBp: FiniteFloat
    dayBp: FiniteFloat


def matched(batch):
    rows = []
    for source in ("treasury", "tips"):
        feed = batch.get(batch.store, source, batch.now)[1]
        if (feed.state != "ok" or not feed.fetchedAt or feed.fetchedAt > batch.now or not feed.batch
                or feed.batch.historicalImport or feed.batch.historicalExtract):
            return {}
        rows.append(feed.batch)
    return {p.sessionDate: p.realPct for p in paired_history(rows[0].rates or [], rows[1].tips or [])
            if -20 <= p.realPct <= 100 and p.sessionDate <= batch.now.date()}


def _basis(lead, levels, stamp):
    if (lead.topic != "chipDivergence" or not lead.packet or lead.packet.focus != lead.topic
            or lead.packet.demo or not valid(lead.packet.facts, stamp)):
        return
    end = lead.packet.facts[0].date
    days = [shift(end, -5), shift(end, -1), end]
    if lead.observedAt != close(end) or any(d not in levels for d in days):
        return
    week, previous, last = [RatePoint(day=d, real=levels[d]) for d in days]
    return RateBasis(capturedAt=stamp, week=week, previous=previous, end=last, due=shift(end, 5),
                     weekBp=round((last.real - week.real) * 100, 4),
                     dayBp=round((last.real - previous.real) * 100, 4))


def read(db, lead, opened, now):
    if lead.topic != "chipDivergence":
        return
    row = db.execute("SELECT payload FROM radar_chip_rates WHERE event=?", (lead.key(),)).fetchone()
    if not row:
        return
    try:
        original = RateBasis.model_validate_json(row[0])
        if not lead.observedAt <= opened <= original.capturedAt <= now:
            return
        levels = {r.day: r.real for r in (original.week, original.previous, original.end)}
        if _basis(lead, levels, original.capturedAt) == original:
            return original
    except (ValueError, RecursionError):
        return


def follow(db, batch, lead, opened, tape, now):
    from .research_radar_followup import FollowUp

    if not lead.observedAt <= opened <= now <= opened + timedelta(days=40):
        return
    rates = matched(batch)
    if not rates:
        return
    data = read(db, lead, opened, now)
    if not data and (new := _basis(lead, rates, now)):
        db.execute("INSERT OR IGNORE INTO radar_chip_rates VALUES(?,?)", (lead.key(), new.model_dump_json()))
        data = read(db, lead, opened, now)
    if (not data or not tape or data.due not in rates or now < close(data.due) + DELAY
            or opened >= close(shift(data.end.day, 1))):
        return
    price = next((p for p in tape.rows if p.day == data.due), None)
    if not price:
        return
    facts = lead.packet.facts
    start = IndexPair(day=data.end.day, sox=facts[30].value, ndx=facts[31].value)
    move = compare(start, price, 5)
    delta = round((rates[data.due] - data.end.real) * 100, 4)
    if delta <= 0:
        explanation = "实际利率未上行，无法检验上行时相对落后的假设。"
    elif move.relativePp > 0:
        explanation = "实际利率上行而半导体跑赢，反驳这一窗口内的相对弱势假设。"
    elif move.relativePp < 0:
        explanation = "实际利率上行且半导体落后。方向一致不能证明因果。"
    else:
        explanation = "两指数表现持平，未见相对弱势。"
    yield FollowUp(kind="chipRates5", through=close(data.due), recordedAt=now, outcome="mixed",
                   title="原观察日后五个交易日 · 实际利率与半导体",
                   text=(f"{data.end.day} 至 {data.due}，十年期实际收益率变化 {delta:+g} bp，"
                         f"半导体 {move.soxPct:+.2f}%，纳斯达克 100 {move.ndxPct:+.2f}%，"
                         f"相差 {move.relativePp:+.2f} 个百分点。{explanation}"),
                   source="美国财政部与 Yahoo Finance", sourceUrl=tips_url(data.due.year))



def packet_for(data):
    from .research_claude import Packet
    from .research_public import PublicFact
    rows = [PublicFact(label="十年期实际收益率变化", date=data.end.day, start=p.day, value=value, unit="bp",
                       source="treasury_tips", url=tips_url(data.end.day.year), basis=f"半导体原窗口 · {n} 个交易日")
            for p, value, n in ((data.previous, data.dayBp, 1), (data.week, data.weekBp, 5))]
    return Packet(subject="半导体原窗口 · 十年期实际收益率", focus="realRates", facts=rows, demo=False)
