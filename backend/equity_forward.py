"""Voluntary, immutable before-open records. Keep these out of reconstructed hit rates."""

from bisect import bisect_left
from collections.abc import Callable
from datetime import UTC, date, datetime
from math import isclose, prod
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .equity_composite import RULE, CompositeCall, pct
from .equity_experiment import Experiment
from .equity_fundamentals import Fundamentals
from .equity_history import HistoryBar, sessions
from .equity_studies import StudyRow, StudyScope, load_history, study_version, versions
from .equity_validation import Horizon, hit
from .market import EQUITY_BAR_DELAY, equity_calendar
from .models import SnapshotId, UtcDatetime
from .research_analysis import BENCHMARK_ID
from .research_models import Input
from .research_store import ResearchStore


class RecordCall(Input):
    version: SnapshotId
    horizon: Horizon


class FrozenCall(BaseModel):
    instrumentId: str
    rule: str
    version: SnapshotId
    recordedAt: UtcDatetime
    call: CompositeCall
    financials: Fundamentals
    spyClose: FiniteFloat
    experiment: Experiment | None = None


class ForwardResult(BaseModel):
    saved: FrozenCall
    entryDate: date
    endDate: date
    status: Literal["waiting", "missing", "revised", "complete"]
    entryOpen: FiniteFloat | None = None
    endClose: FiniteFloat | None = None
    returnPct: FiniteFloat | None = None
    spyReturnPct: FiniteFloat | None = None
    correct: bool | None = None
    experimentCorrect: bool | None = None


class ForwardReview(BaseModel):
    state: Literal["open", "recorded", "unavailable", "readOnly", "closed"]
    deadline: UtcDatetime | None
    entries: list[ForwardResult]


def _period(day: date) -> tuple[datetime, datetime]:
    market = equity_calendar(day.year)
    close = market.session_close(day.isoformat()).to_pydatetime()
    opens = market.session_open(market.next_session(day.isoformat())).to_pydatetime()
    return close + EQUITY_BAR_DELAY, opens


def record(store: ResearchStore, scope: StudyScope, row: StudyRow, requested: RecordCall,
           clock: Callable[[], datetime]) -> None:
    call = row.current
    if scope.demo or scope.readOnly or store.read_only:
        raise ValueError("equity_record_disabled")
    if (not call or not row.financials or call.issue or not call.direction or
            row.version != requested.version or requested.horizon != scope.horizon
            or call.sessionDate != scope.expected):
        raise ValueError("equity_study_changed")
    start, deadline = _period(call.sessionDate)
    key = row.instrumentId
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        now = clock().astimezone(UTC)
        prices, statements = versions(db, [key], now)
        if study_version(scope, key, prices, statements.get(key)) != row.version:
            raise ValueError("equity_study_changed")
        stock = load_history(db, key, prices.get(key), now)
        spy = load_history(db, BENCHMARK_ID, prices.get(BENCHMARK_ID), now)
        if (not stock or stock.through != call.sessionDate or stock.bars[-1].close != call.close
                or not spy or spy.through != call.sessionDate):
            raise ValueError("equity_study_changed")
        # Check inside the write transaction, after data reads and any lock wait.
        now = clock().astimezone(UTC)
        if not start <= now < deadline:
            raise ValueError("equity_record_closed")
        frozen = FrozenCall(instrumentId=key, rule=RULE, version=row.version, recordedAt=now, call=call,
                            financials=row.financials, spyClose=spy.bars[-1].close, experiment=row.experiment)
        changed = db.execute("INSERT OR IGNORE INTO company_equity_call VALUES(?,?,?,?,?)",
                             (key, RULE, call.sessionDate.isoformat(), now.isoformat(), frozen.model_dump_json()))
        if not changed.rowcount:
            raise ValueError("equity_already_recorded")


def _unchanged(series: dict[date, HistoryBar], day: date, original: float) -> bool:
    # A legitimate split rescales all earlier prices. A correction to the
    # anchor is different and cannot silently validate the original decision.
    factor = prod(b.split for d, b in series.items() if d > day and b.split)
    return isclose(series[day].close * factor, original, rel_tol=1e-6)


def evaluate(saved: FrozenCall, stock: dict[date, HistoryBar], spy: dict[date, HistoryBar],
             expected: date, horizon: Horizon) -> ForwardResult:
    day = saved.call.sessionDate
    days = sessions(day.year + 1)
    i = bisect_left(days, day)
    held = days[i:i + horizon + 1]
    result = ForwardResult(saved=saved, entryDate=held[1], endDate=held[-1], status="waiting")
    if held[-1] > expected:
        return result
    if any(d not in stock or d not in spy for d in held):
        result.status = "missing"
        return result
    if not _unchanged(stock, day, saved.call.close) or not _unchanged(spy, day, saved.spyClose):
        result.status = "revised"
        return result
    result.status = "complete"
    result.entryOpen, result.endClose = stock[held[1]].open, stock[held[-1]].close
    result.returnPct = pct(result.entryOpen, result.endClose)
    result.spyReturnPct = pct(spy[held[1]].open, spy[held[-1]].close)
    if saved.call.direction in ("bullish", "bearish"):
        result.correct = hit(saved.call.direction, result.returnPct)
    # Never infer a historical v2 decision from the currently installed weights.
    trial = saved.experiment
    if trial and trial.horizon == horizon and trial.sessionDate == day and trial.direction != "neutral":
        result.experimentCorrect = hit(trial.direction, result.returnPct)
    return result


def review(store: ResearchStore, scope: StudyScope, row: StudyRow) -> ForwardReview | None:
    if scope.demo:
        return None
    result = ForwardReview(state="readOnly" if scope.readOnly else "unavailable", deadline=None, entries=[])
    key = row.instrumentId
    if not scope.readOnly and row.current and row.current.direction:
        start, result.deadline = _period(row.current.sessionDate)
        result.state = "open" if start <= scope.checkedAt < result.deadline else "closed"
    with store.connect() as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='company_equity_call'").fetchone():
            return result
        saved = [FrozenCall.model_validate_json(raw) for raw, in db.execute("""
            SELECT data FROM company_equity_call WHERE instrument=? AND rule=? AND recorded<=?
            ORDER BY session DESC LIMIT 60
        """, (key, RULE, scope.checkedAt.isoformat()))]
        if not saved:
            return result
        if not scope.readOnly and saved[0].call.sessionDate == scope.expected:
            result.state = "recorded"
        prices, _ = versions(db, [key], scope.checkedAt)
        primary = load_history(db, key, prices.get(key), scope.checkedAt)
        market = load_history(db, BENCHMARK_ID, prices.get(BENCHMARK_ID), scope.checkedAt)
    stock = {bar.sessionDate: bar for bar in primary.bars} if primary else {}
    spy = {bar.sessionDate: bar for bar in market.bars} if market else {}
    result.entries = [evaluate(f, stock, spy, scope.expected, scope.horizon) for f in saved]
    return result
