"""Disjoint historical TIPS and semiconductor windows, with a full session of lag."""
from datetime import date, datetime, timedelta
from statistics import median

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from .models import UtcDatetime
from .research_chip_market import IndexPair, Performance, close, compare, last_session, shift, DELAY
from .research_public import PublicFact


TOPIC = "realYieldSox"
INTERVAL = 5
STRIDE = 2 * INTERVAL + 1
MAX_BLOCKS = 12


class RateWindow(BaseModel):
    start: date
    signal: date
    yields: list[FiniteFloat | None] = Field(min_length=6, max_length=6)
    entry: IndexPair
    exit: IndexPair
    changeBp: FiniteFloat | None
    move: Performance | None

    @model_validator(mode="after")
    def checked(self):
        if (any(r is not None and not -20 <= r <= 100 for r in self.yields)
                or shift(self.start, INTERVAL) != self.signal or shift(self.signal, 1) != self.entry.day
                or shift(self.entry.day, INTERVAL) != self.exit.day):
            raise ValueError("invalid_history_period")
        complete = None not in self.yields
        if (self.changeBp != (_change(self.yields) if complete else None)
                or self.move != (compare(self.entry, self.exit, INTERVAL) if complete else None)):
            raise ValueError("invalid_history_comparison")
        return self


def _change(levels):
    return round((levels[-1] - levels[0]) * 100, 6)


class RateHistory(BaseModel):
    asOf: date
    retrievedAt: UtcDatetime
    windows: list[RateWindow] = Field(min_length=1, max_length=MAX_BLOCKS)

    @model_validator(mode="after")
    def ordered(self):
        # Reserve the most recent five intervals for live observations.
        if self.retrievedAt < close(self.asOf) + DELAY or self.asOf != last_session(self.retrievedAt):
            raise ValueError("invalid_history_date")
        end = shift(self.asOf, -INTERVAL)
        for row in self.windows:
            if row.exit.day != end:
                raise ValueError("overlapping_history")
            end = row.start
        return self

    def facts(self):
        matched = [r for r in self.windows if r.move and r.changeBp]
        if len(matched) < 6:
            return []
        facts = []
        for sign, name in [(1, "上行"), (-1, "下行")]:
            selected = [r.move.relativePp for r in matched if sign * r.changeBp > 0]
            if len(selected) < 3:
                continue
            for label, amount, unit in (
                ("样本数", len(selected), "期"), ("半导体跑赢期数", sum(x > 0 for x in selected), "期"),
                ("相对涨跌差中位数", round(median(selected), 6), "个百分点"),
                ("相对涨跌差最小值", min(selected), "个百分点"),
                ("相对涨跌差最大值", max(selected), "个百分点"),
            ):
                facts.append(PublicFact(
                    label=f"实际利率{name} · " + label, unit=unit, value=amount,
                    source="treasury_tips+SOX+NDX", start=self.windows[-1].start, date=self.windows[0].exit.day,
                    url=None, basis="实际利率五期变化 · 隔一收盘后比较五个交易日费城半导体减纳斯达克一百"))
        return facts


def build(tape, levels, stamp):
    if not tape or not levels or tape.rows[-1].day != last_session(stamp):
        return
    rows = tape.rows
    if rows[-1].day not in levels:
        return
    windows = []
    for end in range(len(rows) - 1 - INTERVAL, STRIDE - 1, -STRIDE):
        begin = end - STRIDE
        signal = begin + INTERVAL
        values = [levels.get(p.day) for p in rows[begin:signal+1]]
        entry, exit_row = rows[signal+1], rows[end]
        complete = None not in values
        windows.append(RateWindow(
            start=rows[begin].day, signal=rows[signal].day, yields=values, entry=entry, exit=exit_row,
            changeBp=_change(values) if complete else None,
            move=compare(entry, exit_row, INTERVAL) if complete else None))
        if len(windows) == MAX_BLOCKS:
            break
    if windows:
        return RateHistory(asOf=rows[-1].day, retrievedAt=stamp, windows=windows)


def study(batch, now):
    from .research_chip_rates import matched
    from .research_radar_feeds import read_document

    row = batch.db.execute("SELECT fetched FROM radar_source WHERE source='chips' AND state IN ('ok','unchanged')").fetchone()
    if not row or not row[0]:
        return
    data = read_document(batch.db, "chips", now)
    if not data or not data.tape:
        return
    try:
        latest = data.tape.rows[-1].day
        estimates = matched(batch)
        if not estimates or max(estimates) != latest:
            return
        stamps = [datetime.fromisoformat(row[0])] + [
            batch.get(batch.store, k, now)[1].fetchedAt for k in ("treasury", "tips")]
        if (any(not t or t > now or t.date() < latest for t in stamps)
                or stamps[0] < close(latest) + DELAY or latest != last_session(now)
                or now.date() - latest > timedelta(days=5)):
            return
        return build(data.tape, estimates, max(stamps))
    except (ValueError, OverflowError, TypeError, IndexError, AttributeError):
        return
