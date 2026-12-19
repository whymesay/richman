"""Public price indices. Only pair complete US sessions, never stitch vendors or carry a close forward."""
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
import json
from math import isfinite

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from .market import NEW_YORK, equity_calendar
from .models import UtcDatetime

URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5E{}?range=6mo&interval=1d"
SOX_URL, NDX_URL = URL.format("SOX"), URL.format("NDX")
SOX = "https://finance.yahoo.com/quote/%5ESOX/history/"
NDX = "https://finance.yahoo.com/quote/%5ENDX/history/"
DELAY = timedelta(minutes=90)
TOPICS = ("grid", "gridDemand", "capexCycle", "MU", "NVDA", "MSFT")


@lru_cache(maxsize=900)
def close(day):
    cal = equity_calendar(day.year)
    key = day.isoformat()
    if not cal.is_session(key):
        raise ValueError("not_session")
    return cal.session_close(key).to_pydatetime()


@lru_cache(maxsize=900)
def shift(day, steps):
    # The project calendar starts the prior December. Bound each hop so a
    # long lookback from January can cross the cache boundary.
    while abs(steps) > 10:
        hop = 10 if steps > 0 else -10
        day, steps = shift(day, hop), steps - hop
    return equity_calendar(day.year).session_offset(day.isoformat(), steps).date()


def last_session(now):
    today = now.astimezone(NEW_YORK).date()
    d = equity_calendar(today.year).date_to_session(today.isoformat(), direction="previous").date()
    return d if close(d) + DELAY <= now else shift(d, -1)


def next_due(checked):
    return close(shift(last_session(checked), 1)) + DELAY


def parse_index(body, symbol, now):
    try:
        chart = json.loads(body)["chart"]
        result, = chart["result"]
        meta = result["meta"]
        timestamps = result["timestamp"]
        quote, = result["indicators"]["quote"]
        prices = quote["close"]
        expected = {"symbol": "^" + symbol, "currency": "USD", "instrumentType": "INDEX",
                    "exchangeTimezoneName": "America/New_York", "dataGranularity": "1d", "range": "6mo"}
        if (symbol not in ("SOX", "NDX") or chart.get("error") is not None
                or not all(meta[k] == v for k, v in expected.items())
                or not isinstance(prices, list) or not isinstance(timestamps, list)
                or not 60 <= len(prices) <= 145 or len(prices) != len(timestamps)):
            raise ValueError("invalid_index")
        through = last_session(now)
        data, previous = {}, None
        for stamp, value in zip(timestamps, prices, strict=True):
            if type(stamp) is not int or stamp > now.timestamp() or stamp < (now - timedelta(days=210)).timestamp():
                raise ValueError("index_time")
            instant = datetime.fromtimestamp(stamp, UTC)
            day = instant.astimezone(NEW_YORK).date()
            if previous and day <= previous:
                raise ValueError("index_order")
            previous = day
            if day > through:
                continue
            if (not equity_calendar(day.year).session_open(day.isoformat()) <= instant <= close(day)
                    or type(value) not in (int, float) or not isfinite(value) or not 1 <= value <= 1_000_000):
                raise ValueError("index_close")
            data[day] = round(value, 4)
        if through not in data:
            raise ValueError("index_delayed")
        return data
    except (AttributeError, IndexError, KeyError, OverflowError, TypeError) as exc:
        raise ValueError("invalid_index") from exc


class IndexPair(BaseModel):
    day: date
    sox: FiniteFloat = Field(ge=1, le=1_000_000)
    ndx: FiniteFloat = Field(ge=1, le=1_000_000)


class Tape(BaseModel):
    rows: list[IndexPair] = Field(min_length=60, max_length=145)

    @model_validator(mode="after")
    def validate_sessions(self):
        if any(shift(a.day, 1) != b.day for a, b in zip(self.rows, self.rows[1:])):
            raise ValueError("index_gap")
        return self


def pair(sox, ndx):
    if sox.keys() != ndx.keys():
        raise ValueError("index_dates")
    return Tape(rows=[IndexPair(day=day, sox=sox[day], ndx=ndx[day]) for day in sorted(sox)])


class Performance(BaseModel):
    start: date
    end: date
    sessions: int
    soxPct: FiniteFloat
    ndxPct: FiniteFloat
    relativePp: FiniteFloat


def compare(start, end, sessions):
    a, b = (end.sox / start.sox - 1) * 100, (end.ndx / start.ndx - 1) * 100
    return Performance(start=start.day, end=end.day, sessions=sessions,
                       soxPct=round(a, 4), ndxPct=round(b, 4), relativePp=round(a - b, 4))


def packet_for(tape, now):
    from .research_claude import Packet
    from .research_public import PublicFact

    if not tape or tape.rows[-1].day != last_session(now):
        return
    facts = []
    for start, end in reversed(list(zip(tape.rows[-11:-1], tape.rows[-10:], strict=True))):
        changes = compare(start, end, 1)
        for label, value, unit, url in (
            ("费城半导体指数单日变化", changes.soxPct, "%", SOX),
            ("纳斯达克 100 单日变化", changes.ndxPct, "%", NDX),
            ("半导体相对纳斯达克 100 涨跌差", changes.relativePp, "个百分点", SOX),
        ):
            facts.append(PublicFact(label=label, value=value, unit=unit, date=end.day,
                                    source="Yahoo Finance", url=url, basis="日收盘相对前一交易日 · 价格指数"))
    return Packet(subject="半导体与纳斯达克 100 · 同日涨跌", focus="grid", facts=facts, demo=False)



def needed(db, now):
    # No eligible research, no index downloads. Six full closes cover the entry
    # reference and subsequent one- and five-session comparisons.
    for stamp, raw, event in db.execute("""
            SELECT opened,payload,id FROM radar_event
            WHERE opened BETWEEN ? AND ? AND coalesce(reason,'') NOT IN ('invalid','revised','interval')
            AND json_valid(payload) AND json_extract(payload,'$.level')='priority'
            ORDER BY opened DESC LIMIT 100""",
            ((now - timedelta(days=16)).isoformat(), now.isoformat())):
        try:
            from .research_radar_signals import Lead
            lead = Lead.model_validate_json(raw)
            if lead.key() != event or lead.observedAt > now:
                continue
            if (lead.topic == "rateTransmission" and lead.linkedResearch) or (lead.topic == "weekReview" and lead.weeklyReports):
                if lead.topic == "weekReview":
                    from .research_weekly import consistent, next_window
                    if not consistent(lead, datetime.fromisoformat(stamp)):
                        continue
                    end, kind = next_window(lead.observedAt.date())[1], "weekFunding"
                else:
                    end, kind = shift(lead.observedAt.date(), 5), "transmission5"
                if now >= close(end) + DELAY and not db.execute(
                        "SELECT 1 FROM radar_followup WHERE event=? AND kind=?", (event, kind)).fetchone():
                    cached = db.execute("SELECT json_extract(document,'$.tape.rows[#-1].day') FROM radar_source "
                                        "WHERE source='chips' AND json_valid(document)").fetchone()
                    if not cached or not cached[0] or cached[0] < end.isoformat():
                        return True
            if eligible(lead) and anchor(datetime.fromisoformat(stamp)) > now.date() - timedelta(days=14):
                if not db.execute("SELECT 1 FROM radar_chip_basis WHERE event=? AND complete=1", (event,)).fetchone():
                    return True
        except (ValueError, RecursionError):
            continue
    return False


def anchor(opened):
    """First official close strictly after local detection, including an intraday detection."""
    today = opened.astimezone(NEW_YORK).date()
    d = equity_calendar(today.year).date_to_session(today.isoformat(), direction="next").date()
    return d if close(d) > opened else shift(d, 1)



class MarketReview(BaseModel):
    lastEligible: date
    baseDate: date
    firstDate: date
    fifthDate: date
    dates: list[IndexPair]
    before: Performance | None
    first: Performance | None
    fifth: Performance | None
    revised: bool
    capturedAt: UtcDatetime | None


class Archive(BaseModel):
    opened: UtcDatetime
    stamps: list[IndexPair] = Field(default_factory=list, max_length=5)
    revision: bool = False
    captured: UtcDatetime | None = None


def _read(db, key, opened, now):
    raw = db.execute("SELECT payload FROM radar_chip_basis WHERE event=?", (key,)).fetchone()
    if not raw:
        return Archive(opened=opened)
    state = Archive.model_validate_json(raw[0])
    dates = [p.day for p in state.stamps]
    day = anchor(opened)
    if (state.opened != opened or not state.captured or state.captured > now or state.captured < opened
            or sorted(set(dates)) != dates or not set(dates) <= {shift(day, n) for n in (-6, -1, 0, 1, 5)}
            or any(close(d) + DELAY > state.captured for d in dates)):
        raise ValueError("market_review_dates")
    return state


def eligible(lead):
    return (lead.level == "priority" and lead.topic in (*TOPICS, "chipDivergence")
            and lead.packet is not None and not lead.packet.demo)


def review(db, lead, opened, now, *, tape=None):
    if not eligible(lead) or not lead.observedAt <= opened <= now:
        return
    key = lead.key()
    day = anchor(opened)
    prior, last, first, fifth = [shift(day, n) for n in (-6, -1, 1, 5)]
    try:
        state = _read(db, key, opened, now)
    except (ValueError, RecursionError):
        return
    saved = {p.day: p for p in state.stamps}
    if tape and close(tape.rows[-1].day) + DELAY <= now:
        dirty = False
        for row in tape.rows:
            if row.day not in (prior, last, day, first, fifth):
                continue
            if row.day not in saved:
                saved[row.day] = row
                dirty = True
            elif saved[row.day] != row and not state.revision:
                state.revision = dirty = True
        if dirty:
            state.stamps = [saved[d] for d in sorted(saved)]
            state.captured = now
            db.execute("""INSERT INTO radar_chip_basis(event,payload,complete) VALUES(?,?,?)
                          ON CONFLICT(event) DO UPDATE SET payload=excluded.payload,complete=excluded.complete""",
                       (key, state.model_dump_json(), int(len(saved) == 5)))
    return MarketReview(
        baseDate=day, firstDate=first, fifthDate=fifth, lastEligible=last_session(now), dates=state.stamps,
        before=compare(saved[prior], saved[last], 5) if prior in saved and last in saved else None,
        first=compare(saved[day], saved[first], 1) if day in saved and first in saved else None,
        fifth=compare(saved[day], saved[fifth], 5) if day in saved and fifth in saved else None,
        revised=state.revision, capturedAt=state.captured,
    )


def record(db, lead, opened, now, tape, done):
    from .research_radar_followup import FollowUp
    if not tape or not eligible(lead) or now - opened > timedelta(days=45):
        return
    study = review(db, lead, opened, now, tape=tape)
    if not study:
        return
    for result in (study.first, study.fifth):
        if not result or (lead.key(), "chips" + str(result.sessions)) in done:
            continue
        yield FollowUp(
            kind="chips" + str(result.sessions), through=close(result.end), recordedAt=now,
            title=f"预警后市场对照 · {result.sessions} 个交易日",
            text=(f"{result.start} 至 {result.end}，费城半导体指数 {result.soxPct:+.2f}%，"
                  f"纳斯达克 100 {result.ndxPct:+.2f}%，相差 {result.relativePp:+.2f} 个百分点。"
                  "仅作市场对照，不验证因果或交易收益。"),
            outcome="mixed", source="Yahoo Finance · 费城半导体指数", sourceUrl=SOX,
        )
