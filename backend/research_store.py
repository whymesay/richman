import sqlite3
import time
from collections.abc import Callable, Collection, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from itertools import islice
from json import dumps, loads
from pathlib import Path
from threading import Lock
from typing import Literal, TypeVar
from uuid import uuid4

from pydantic import BaseModel, TypeAdapter

from . import research_macro_archive as cpi_archive
from .company_records import COMPANY_SCHEMA
from .news_archive import SCHEMA as NEWS_SCHEMA
from .models import Instrument, Overview
from .research_agent_archive import MAX_AGE, read_agent_result
from .research_claude import CLAUDE_SCHEMA
from .research_radar_store import RADAR_SCHEMA
from .research_public import PUBLIC_SCHEMA
from .polymarket_archive import SCHEMA as MARKET_ARCHIVE_SCHEMA
from .research_alerts import ALERT_SCHEMA, evaluate_alerts
from .research_macro_events import CpiSourceStatus, Release, Snapshot
from .research_analysis import (
    EVENT_WINDOW, ROLLING_PROBABILITY_SAMPLE_INTERVAL, assets_for, event_evidence_versions, filing_archive,
    key, macro_evidence, news_available_at, news_matches, with_event_analysis,
)
from .research_earnings_archive import EARNINGS_SCHEMA
from . import research_positions as positions_db
from .research_positions import POSITIONS_SCHEMA
from .research_metrics import BacktestResult, PortfolioPosition, Prediction, PredictionEvaluation, backtest_direction
from .research_model import ModelReadError, model_failure, service_id
from .research_models import (
    AnswerPage, AnswerSummary, EvidenceItem, FinancialEvent, MarketMark, ModelCooldown, ModelDiagnostic,
    Monitor, MonitorDraft, MonitorEdit, Nature, NotificationDelivery, ReportSummary,
    AgentTaskRequest, AgentTaskResult, ResearchPeriod, ResearchReport, RunRecord, SavedCounterEvidenceDecision, StoredEventAnalysis,
    StoredFinancialEvent, StoredRun, Thesis, ThesisDraft, ThesisEdit, WorkspaceResult,
)
from .research_sources import CalendarRelease, CalendarSubscription, SourceBatch
from .research_cashflow import CASHFLOW_SCHEMA
from .research_wealth import WEALTH_SCHEMA


TERMINAL_TASK_STATUSES = frozenset({"completed", "failed", "needs_review", "cancelled"})


SCHEMA = """
CREATE TABLE IF NOT EXISTS research_run (
    id TEXT PRIMARY KEY, task_id TEXT, started TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS active_research ON research_run(status, started);
CREATE INDEX IF NOT EXISTS research_run_started ON research_run(started);
CREATE INDEX IF NOT EXISTS research_run_task ON research_run(task_id) WHERE task_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS research_report (
    id TEXT PRIMARY KEY REFERENCES research_run(id), period TEXT NOT NULL, created TEXT NOT NULL,
    data TEXT NOT NULL, sources TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS report_created ON research_report(created DESC);
CREATE INDEX IF NOT EXISTS report_period_created ON research_report(period, created);
CREATE TABLE IF NOT EXISTS research_quality (
    report_id TEXT PRIMARY KEY REFERENCES research_report(id), data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_answer (id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workspace_favorite (answer_id TEXT PRIMARY KEY REFERENCES workspace_answer(id));
CREATE TABLE IF NOT EXISTS autopilot_preferences (
    id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS autopilot_push_subscription (
    id TEXT PRIMARY KEY, endpoint TEXT NOT NULL UNIQUE, data TEXT NOT NULL, created TEXT NOT NULL,
    updated TEXT NOT NULL, last_error TEXT, last_sent TEXT
);
CREATE TABLE IF NOT EXISTS autopilot_push_event (
    fingerprint TEXT PRIMARY KEY, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_agent_task (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL, request TEXT,
    priority INTEGER NOT NULL DEFAULT 50, attempts INTEGER NOT NULL DEFAULT 0,
    available_at TEXT, lease_until TEXT, worker_id TEXT, isolated INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS research_agent_task_created ON research_agent_task(created DESC);
CREATE INDEX IF NOT EXISTS research_agent_task_recent ON research_agent_task(status, created DESC, id DESC);
CREATE TABLE IF NOT EXISTS research_agent_control (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL DEFAULT 0,
    paused INTEGER NOT NULL DEFAULT 0, allow_acp INTEGER NOT NULL DEFAULT 0,
    last_report TEXT, scanned TEXT, topics INTEGER, acp_route TEXT, article_seq INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS research_agent_backoff (
    service TEXT PRIMARY KEY, until TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_agent_source (
    version TEXT PRIMARY KEY, report_id TEXT NOT NULL REFERENCES research_report(id),
    topic TEXT NOT NULL, checked TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS research_agent_source_lookup ON research_agent_source(report_id,topic,checked DESC);
CREATE TABLE IF NOT EXISTS research_agent_web_raw (
    digest TEXT PRIMARY KEY, body BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS research_agent_web_search (
    version TEXT PRIMARY KEY, report_id TEXT NOT NULL REFERENCES research_report(id),
    topic TEXT NOT NULL, searched TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS research_agent_web_lookup ON research_agent_web_search(report_id,topic,searched DESC);
CREATE TABLE IF NOT EXISTS research_agent_source_job (
    report_id TEXT NOT NULL REFERENCES research_report(id), topic TEXT NOT NULL, owner TEXT NOT NULL,
    retry_at TEXT NOT NULL, PRIMARY KEY(report_id,topic)
);
CREATE TABLE IF NOT EXISTS research_agent_pending (
    topic TEXT PRIMARY KEY, priority INTEGER NOT NULL, observed TEXT NOT NULL,
    fingerprint TEXT NOT NULL, origin TEXT NOT NULL, kinds TEXT NOT NULL, first_seen TEXT
);
CREATE TABLE IF NOT EXISTS research_agent_origin (
    task_id TEXT PRIMARY KEY REFERENCES research_agent_task(id),
    topic TEXT NOT NULL, fingerprint TEXT NOT NULL, report_id TEXT NOT NULL REFERENCES research_report(id),
    UNIQUE(topic, fingerprint)
);
CREATE INDEX IF NOT EXISTS research_agent_topic ON research_agent_origin(topic);
CREATE INDEX IF NOT EXISTS research_agent_report ON research_agent_origin(report_id);
CREATE TABLE IF NOT EXISTS research_delivery (
    signal_id TEXT NOT NULL, channel_id TEXT NOT NULL, report_id TEXT NOT NULL REFERENCES research_report(id),
    channel TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt TEXT, claim_until TEXT, sent_at TEXT,
    PRIMARY KEY(signal_id, channel_id)
);
CREATE INDEX IF NOT EXISTS research_delivery_due ON research_delivery(next_attempt) WHERE next_attempt IS NOT NULL;
CREATE INDEX IF NOT EXISTS research_delivery_report ON research_delivery(report_id);
CREATE TABLE IF NOT EXISTS market_snapshot (
    id TEXT PRIMARY KEY, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_snapshot (
    report_id TEXT NOT NULL REFERENCES research_report(id), instrument_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES market_snapshot(id), observed TEXT NOT NULL,
    PRIMARY KEY(report_id, instrument_id)
);
CREATE INDEX IF NOT EXISTS instrument_snapshots ON report_snapshot(instrument_id, observed DESC);
CREATE TABLE IF NOT EXISTS research_evidence (id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS macro_vintage (
    series TEXT NOT NULL, period TEXT NOT NULL, observed TEXT NOT NULL, value REAL NOT NULL,
    evidence_id TEXT REFERENCES research_evidence(id), vendor TEXT NOT NULL DEFAULT 'fred', vintage TEXT,
    PRIMARY KEY(series, period, observed)
);
CREATE INDEX IF NOT EXISTS macro_replay ON macro_vintage(series, observed DESC, period DESC) WHERE evidence_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS prediction_observation (
    series TEXT NOT NULL, mark_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(series, mark_id)
);
CREATE TABLE IF NOT EXISTS prediction_window (
    series TEXT NOT NULL, mark_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(series, mark_id)
);
CREATE TABLE IF NOT EXISTS financial_event (id TEXT PRIMARY KEY, published TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS event_published ON financial_event(published DESC);
CREATE TABLE IF NOT EXISTS financial_event_analysis (
    event_id TEXT NOT NULL REFERENCES financial_event(id), revision INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(event_id, revision)
);
CREATE TABLE IF NOT EXISTS research_thesis (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS thesis_revision (
    thesis_id TEXT NOT NULL REFERENCES research_thesis(id), revision INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(thesis_id, revision)
);
CREATE TABLE IF NOT EXISTS monitor_rule (
    id TEXT PRIMARY KEY, enabled INTEGER NOT NULL, next_run TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS monitor_due ON monitor_rule(enabled, next_run);
CREATE TABLE IF NOT EXISTS monitor_recovery (
    monitor_id TEXT PRIMARY KEY REFERENCES monitor_rule(id), revision INTEGER NOT NULL,
    retry_count INTEGER NOT NULL, next_retry TEXT, last_error TEXT, last_success TEXT
);
CREATE TABLE IF NOT EXISTS prediction (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prediction_evaluation (id TEXT PRIMARY KEY REFERENCES prediction(id), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS portfolio_position (instrument_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS research_watchlist (instrument_id TEXT PRIMARY KEY NOT NULL);
CREATE TABLE IF NOT EXISTS equity_opinion (
    demo INTEGER NOT NULL, instrument TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (demo, instrument, revision)
);
CREATE TABLE IF NOT EXISTS research_listing (instrument_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS research_calendar_subscription (position INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS research_feed_preference (feed TEXT PRIMARY KEY, vendors TEXT NOT NULL);
"""
Model = TypeVar("Model", bound=BaseModel)
MARKS = TypeAdapter(list[MarketMark])
RETRY_DELAY = timedelta(minutes=5)
MAX_MONITOR_RETRIES = 3
RUN_TIMEOUT = timedelta(minutes=20)
DELIVERY_LEASE = timedelta(minutes=1)
MONITOR_RECOVERY_FIELDS = {"retryCount", "nextRetryAt", "lastError", "lastSuccessAt"}
MONITOR_SELECT = """
    SELECT json_set(m.data, '$.retryCount', coalesce(r.retry_count, 0), '$.nextRetryAt', r.next_retry,
                    '$.lastError', r.last_error, '$.lastSuccessAt', r.last_success)
    FROM monitor_rule AS m LEFT JOIN monitor_recovery AS r ON r.monitor_id = m.id AND r.revision = m.revision
"""


class ProbabilityWindow(BaseModel):
    marks: list[MarketMark]
    alerted_direction: Literal[-1, 0, 1] = 0


@dataclass(frozen=True)
class ProbabilityObservation:
    series: str
    mark: MarketMark
    evidence: EvidenceItem
    tracked: bool
    window: ProbabilityWindow | None = None


@dataclass(frozen=True)
class ArchiveFilters:
    start: date | None = None
    end: date | None = None
    instrument: str | None = None
    thesis: str | None = None
    task: str | None = None
    cursor: tuple[str, str] | None = None
    newer: bool = False


@dataclass
class ArchivePage[Item]:
    items: list[Item]
    previous: tuple[str, str] | None
    next: tuple[str, str] | None


def _archive_page(
    db: sqlite3.Connection, select: str, timestamp: Literal["created", "published"], limit: int,
    filters: ArchiveFilters, conditions: list[str], params: list[str],
) -> ArchivePage[tuple]:
    column = f"entry.{timestamp}"
    if filters.start is not None:
        conditions.append(f"{column} >= ?")
        params.append(filters.start.isoformat())
    if filters.end is not None and filters.end < date.max:
        conditions.append(f"{column} < ?")
        params.append((filters.end + timedelta(days=1)).isoformat())
    if filters.cursor is not None:
        at, entry_id = filters.cursor
        comparison, id_comparison = (">", "<") if filters.newer else ("<", ">")
        conditions.append(f"{column} {comparison}= ? AND ({column} {comparison} ? OR entry.id {id_comparison} ?)")
        params.extend((at, at, entry_id))
    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    order = f"{column} ASC, entry.id DESC" if filters.newer else f"{column} DESC, entry.id ASC"
    rows = db.execute(f"{select} {where} ORDER BY {order} LIMIT ?", (*params, limit + 1)).fetchall()
    has_more = len(rows) > limit
    if has_more:
        rows.pop()
    if not rows:
        return ArchivePage(rows, None, None)
    if filters.newer:
        rows.reverse()
    has_previous, has_next = ((has_more, True) if filters.newer else (filters.cursor is not None, has_more))
    return ArchivePage(rows, (rows[0][1], rows[0][0]) if has_previous else None,
                       (rows[-1][1], rows[-1][0]) if has_next else None)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _row(row: sqlite3.Row | None, model: type[Model]) -> Model | None:
    return None if row is None else model.model_validate_json(row[0])


def _rows(cursor: sqlite3.Cursor, model: type[Model]) -> list[Model]:
    return [model.model_validate_json(row[0]) for row in cursor]


_RECOVERY_NOTICE = "进程重启后已恢复任务，任务将从最新请求重新执行。"

# A manual retry of an old hypothesis must not race a later assignment on the same topic.
_SUPERSEDED = """EXISTS (
    SELECT 1 FROM research_agent_origin o JOIN research_agent_origin newer
    ON newer.topic=o.topic AND newer.rowid>o.rowid WHERE o.task_id=research_agent_task.id
)"""


def _task_timestamp(value) -> datetime | None:
    # A damaged scheduling field must not make unrelated rows unreadable or
    # turn an unknown instant into the current time.
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def _agent_view(row) -> AgentTaskResult | None:
    task_id, created, status, data, newer, topic, report_id = row
    task = read_agent_result(data, task_id, status, topic=topic, report_id=report_id)
    if not task:
        # Never publish corrupt content or silently reconstruct its original permissions.
        stamp = _task_timestamp(created)
        if stamp is None or not isinstance(task_id, str):
            return None
        return AgentTaskResult(id=task_id, createdAt=stamp, question="无法校验任务归档", status="failed",
                               rounds=0, toolCalls=0, retryBlocked="invalid_archive")
    if newer and not task.retryBlocked and status in ("failed", "needs_review", "cancelled"):
        task.retryBlocked = "superseded"
    return task


def _isolate_agent_task(db, task_id: str) -> None:
    # Preserve raw bytes for local recovery. Never infer isolation from the embedded
    # status, which might itself be a malformed or expired version of the task.
    db.execute("""UPDATE research_agent_task SET status='failed',isolated=1,available_at=NULL,worker_id=NULL,lease_until=NULL
                  WHERE id=? AND status IN ('queued','running')""", (task_id,))


def _expire_queued(db, task: AgentTaskResult, now: datetime) -> bool:
    """Retire only queued automatic work under the same lock as dispatch or claim."""
    origin = task.origin
    if not origin or (origin.reportAsOf or origin.asOf) >= now - MAX_AGE:
        return False
    expired = task.model_copy(update={
        "status": "cancelled", "retryBlocked": "expired", "nextRetryAt": None, "waitingForEvidence": False,
        "limitations": [*task.limitations, "排队期间原报告已超过 48 小时，任务已取消。"],
    })
    if not db.execute("""
        UPDATE research_agent_task SET status='cancelled',data=?,available_at=NULL,lease_until=NULL,worker_id=NULL
        WHERE id=? AND status='queued'
    """, (expired.model_dump_json(), task.id)).rowcount:
        return False
    # Release only this scheduling key. A fresh report may legitimately
    # repeat a slow-moving observation that was never investigated.
    db.execute("UPDATE research_agent_origin SET fingerprint=? WHERE task_id=?", (key("expired", task.id), task.id))
    return True


_STALE_QUEUE = """
    FROM research_agent_task t JOIN research_agent_origin o ON o.task_id=t.id
    JOIN research_report r ON r.id=o.report_id WHERE t.status='queued' AND r.created<?
"""


def has_stale_queue(db, now: datetime) -> bool:
    return bool(db.execute("SELECT 1 " + _STALE_QUEUE + " LIMIT 1", (_iso(now - MAX_AGE),)).fetchone())


def expire_stale_queue(db, now: datetime) -> None:
    rows = db.execute("SELECT t.id,t.data,o.topic,o.report_id,r.created " + _STALE_QUEUE,
                      (_iso(now - MAX_AGE),)).fetchall()
    for task_id, data, topic, report_id, created in rows:
        task = read_agent_result(data, task_id, "queued", topic=topic, report_id=report_id)
        if not task or _task_timestamp(created) != (task.origin.reportAsOf or task.origin.asOf):
            _isolate_agent_task(db, task_id)
            continue
        _expire_queued(db, task, now)


# SQLite orders a damaged timestamp such as "unknown" after every valid
# ISO timestamp. Do not allow it to reserve a worker or hide a job forever.
_LEASE_TIME = "lease_until GLOB '????-??-??T*' AND julianday(lease_until) IS NOT NULL"
_DUE_TASK = """(available_at IS NULL OR available_at <= ? OR julianday(available_at) IS NULL
               OR available_at NOT GLOB '????-??-??T*')"""
_EXPIRED_TASK = f"lease_until IS NOT NULL AND (lease_until <= ? OR NOT ({_LEASE_TIME}))"


def _requeue_running(db, now: datetime, *, expired: bool = False, owner: str | None = None) -> list[AgentTaskResult]:
    """Recover running rows under the caller's write lock without repairing corrupt identities or statuses."""
    if expired:
        where, args = _EXPIRED_TASK, (_iso(now),)
    elif owner is not None:
        where, args = "worker_id = ?", (owner,)
    else:
        where, args = "lease_until IS NULL", ()
    rows = db.execute(f"""
        SELECT id, data, attempts, lease_until FROM research_agent_task
        WHERE status = 'running' AND {where} ORDER BY priority DESC, created, id
    """, args).fetchall()
    recovered = []
    for task_id, data, attempts, lease in rows:
        try:
            state = AgentTaskResult.model_validate_json(data)
            if (state.id != task_id or state.status != "running" or state.attempts != attempts or state.retryBlocked
                    or state.archiveWarnings or state.archiveCorrections or state.evidenceNumbers
                    or lease is not None and _task_timestamp(lease) is None):
                raise ValueError
        except (TypeError, ValueError):
            _isolate_agent_task(db, task_id)
            continue
        state = state.model_copy(update={
            "status": "queued", "nextRetryAt": None,
            "limitations": list(dict.fromkeys([*state.limitations, _RECOVERY_NOTICE])),
        })
        db.execute("""
            UPDATE research_agent_task
            SET status = 'queued', data = ?, available_at = ?, lease_until = NULL, worker_id = NULL
            WHERE id = ? AND status = 'running'
        """, (state.model_dump_json(), _iso(now), task_id))
        recovered.append(state)
    return recovered


def _calendar_subscriptions(db: sqlite3.Connection) -> list[CalendarSubscription]:
    return _rows(db.execute("SELECT data FROM research_calendar_subscription ORDER BY position"), CalendarSubscription)


def calendar_revision(subscriptions: Collection[CalendarSubscription]) -> str:
    return key(*(subscription.model_dump_json() for subscription in subscriptions))


def _latest_report_row(
    db: sqlite3.Connection, period: ResearchPeriod | None, column: Literal["marks", "data"],
    before: datetime | None = None,
) -> sqlite3.Row | None:
    columns = "id, json_extract(data, '$.marks')" if column == "marks" else "data"
    cutoff = _iso(before) if before else None
    return db.execute(f"""
        SELECT {columns} FROM research_report WHERE (? IS NULL OR period = ?) AND (? IS NULL OR created < ?)
        ORDER BY created DESC, rowid DESC LIMIT 1
    """, (period, period, cutoff, cutoff)).fetchone()


def _archive_evidence(db: sqlite3.Connection, items: list[EvidenceItem]) -> None:
    db.executemany("INSERT OR IGNORE INTO research_evidence VALUES (?, ?)",
                   ((item.id, item.model_dump_json()) for item in items))


def _archive_macro(db: sqlite3.Connection, batch: SourceBatch, at: datetime) -> None:
    observed = _iso(at)
    for series in batch.macro:
        status = batch.macro_status(series.id)
        if status and status.status != "fresh":
            continue
        source = status.source if status else f"fred:{series.id}"
        vendor = source.split(":", 1)[0]
        # 每个观察期内的 observed 唯一。SQLite 取 MAX 所在行的值和版本。
        known = {period: (value, vintage, last_seen) for period, value, vintage, last_seen in db.execute("""
            SELECT period, value, vintage, MAX(observed) FROM macro_vintage
            WHERE series = ? AND vendor = ? GROUP BY period
        """, (series.id, vendor))}
        seen_periods = {period for period, in db.execute("SELECT DISTINCT period FROM macro_vintage WHERE series = ?", (series.id,))}
        for point in series.observations:
            period, vintage = point.date.isoformat(), point.vintageDate.isoformat()
            previous = known.get(period)
            if previous is not None:
                old_value, old_vintage, last_seen = previous
                if old_vintage and vintage < old_vintage:
                    continue
                if old_value == point.value:
                    if vendor != "fred" and (old_vintage is None or vintage > old_vintage):
                        db.execute("UPDATE macro_vintage SET vintage = ? WHERE series = ? AND period = ? AND observed = ?",
                                   (vintage, series.id, period, last_seen))
                    continue
            evidence_id = None
            if previous is not None or (known and period not in seen_periods):
                item = macro_evidence(series, point, at, source)
                evidence_id = item.id
                db.execute("INSERT OR IGNORE INTO research_evidence VALUES (?, ?)", (item.id, item.model_dump_json()))
            db.execute("""
                INSERT OR IGNORE INTO macro_vintage(series, period, observed, value, evidence_id, vendor, vintage)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (series.id, period, observed, point.value, evidence_id, vendor, vintage))


class ResearchConflict(Exception):
    pass


def _save_monitor_recovery(db: sqlite3.Connection, monitor: Monitor) -> None:
    db.execute("""
        INSERT INTO monitor_recovery VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(monitor_id) DO UPDATE SET
        revision = excluded.revision, retry_count = excluded.retry_count, next_retry = excluded.next_retry,
        last_error = excluded.last_error, last_success = excluded.last_success
    """, (monitor.id, monitor.revision, monitor.retryCount, _iso(monitor.nextRetryAt) if monitor.nextRetryAt else None,
          monitor.lastError, _iso(monitor.lastSuccessAt) if monitor.lastSuccessAt else None))


def _complete_run(db: sqlite3.Connection, run: StoredRun, now: datetime, status: str, reason: str | None,
                  success_at: datetime | None = None) -> None:
    done = run.model_copy(update={"status": status, "completedAt": now, "reason": reason})
    cursor = db.execute("UPDATE research_run SET status = ?, data = ? WHERE id = ? AND status = 'running'",
                        (done.status, done.model_dump_json(), done.id))
    if cursor.rowcount != 1:
        raise ResearchConflict("run_expired")
    market_closed = reason == "probability_market_closed"
    if run.monitorRevision is None or (not run.scheduled and success_at is None and not market_closed):
        return
    monitor = _row(db.execute(MONITOR_SELECT + "WHERE m.id = ? AND m.revision = ?",
                              (run.taskId, run.monitorRevision)).fetchone(), Monitor)
    if monitor is None:
        return
    if market_closed and monitor.polymarketTracking is not None:
        monitor.enabled = False
        monitor.retryCount = 0
        monitor.nextRetryAt = None
        monitor.lastError = None
        db.execute("UPDATE monitor_rule SET enabled = 0, data = ? WHERE id = ?",
                   (monitor.model_dump_json(exclude=MONITOR_RECOVERY_FIELDS), monitor.id))
    elif run.scheduled:
        failed = status == "failed"
        retry_at = now + RETRY_DELAY
        monitor.retryCount = run.retryAttempt if failed else 0
        monitor.nextRetryAt = (retry_at if failed and run.retryAttempt < MAX_MONITOR_RETRIES
                               and retry_at < monitor.nextRunAt else None)
        monitor.lastError = reason if failed else None
    if success_at is not None:
        monitor.lastSuccessAt = success_at
    _save_monitor_recovery(db, monitor)


def _expire_runs(db: sqlite3.Connection, now: datetime) -> None:
    expired = _rows(db.execute("SELECT data FROM research_run WHERE status = 'running' AND started <= ?",
                               (_iso(now - RUN_TIMEOUT),)), StoredRun)
    for run in expired:
        _complete_run(db, run, now, "failed", "run_interrupted")


def _migrate_rolling_schedules(db: sqlite3.Connection) -> None:
    # Keep pending retries ahead of their original regular run during migration.
    monitors = _rows(db.execute(MONITOR_SELECT + """
        WHERE m.enabled = 1 AND r.next_retry IS NULL
          AND json_extract(m.data, '$.trigger') = 'probability'
          AND json_extract(m.data, '$.polymarketTracking.mode') = 'rolling_hour'
    """), Monitor)
    for monitor in monitors:
        interval = timedelta(minutes=monitor.intervalMinutes)
        if interval <= ROLLING_PROBABILITY_SAMPLE_INTERVAL:
            continue
        # An edit can schedule the next run from a time later than the last run.
        anchor = monitor.nextRunAt - interval
        if monitor.lastRunAt is not None:
            anchor = max(anchor, monitor.lastRunAt)
        candidate = anchor + ROLLING_PROBABILITY_SAMPLE_INTERVAL
        if candidate < monitor.nextRunAt:
            next_at = _iso(candidate)
            db.execute("UPDATE monitor_rule SET next_run = ?, data = json_set(data, '$.nextRunAt', ?) WHERE id = ?",
                       (next_at, next_at, monitor.id))


class ResearchStore:
    def __init__(self, path: Path | None = None, *, read_only: bool = False):
        self.path = path
        self.read_only = read_only
        if read_only:
            if path is None:
                raise ValueError("Read-only research requires a database file")
            self.target = f"{path.resolve().as_uri()}?mode=ro"
        else:
            self.target = str(path) if path is not None else f"file:research-{uuid4().hex}?mode=memory&cache=shared"
        self.lock = Lock()
        self.initialized = read_only
        self.keeper: sqlite3.Connection | None = None
        # Only read-only price views share decoded snapshots. Use the full
        # archived JSON as the key: fetchedAt is not part of a snapshotId.
        self._screen_snapshot = lru_cache(maxsize=32)(Overview.model_validate_json)

    def close(self) -> None:
        with self.lock:
            self._screen_snapshot.cache_clear()
            if self.keeper is not None:
                self.keeper.close()
                self.keeper = None
                self.initialized = False

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.target, uri=self.path is None or self.read_only, timeout=10, check_same_thread=False)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 10000")
        return db

    def _initialize(self) -> None:
        with self.lock:
            if self.initialized:
                return
            if self.path is not None:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self.path.touch(mode=0o600, exist_ok=True)
            else:
                self.keeper = self._connect()
            db = self.keeper if self.keeper is not None else self._connect()
            try:
                if self.path is not None:
                    db.execute("PRAGMA journal_mode = WAL")
                db.executescript(SCHEMA + COMPANY_SCHEMA + cpi_archive.SCHEMA + EARNINGS_SCHEMA + POSITIONS_SCHEMA
                                 + ALERT_SCHEMA + MARKET_ARCHIVE_SCHEMA + WEALTH_SCHEMA + CASHFLOW_SCHEMA + PUBLIC_SCHEMA + CLAUDE_SCHEMA + RADAR_SCHEMA
                                 + NEWS_SCHEMA)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if not any(col[1] == "grid_hours" for col in db.execute("PRAGMA table_info(radar_control)")):
                        db.execute("ALTER TABLE radar_control ADD COLUMN grid_hours INTEGER NOT NULL DEFAULT 12")
                    if not any(col[1] == "valid_until" for col in db.execute("PRAGMA table_info(radar_event)")):
                        db.execute("ALTER TABLE radar_event ADD COLUMN valid_until TEXT")
                        db.execute("""UPDATE radar_event SET valid_until=coalesce(
                            CASE WHEN json_valid(payload) THEN replace(json_extract(payload,'$.expiresAt'),'Z','+00:00') END,
                            opened)""")
                    macro_columns = {row[1] for row in db.execute("PRAGMA table_info(macro_vintage)")}
                    if "vendor" not in macro_columns:
                        db.execute("ALTER TABLE macro_vintage ADD COLUMN vendor TEXT NOT NULL DEFAULT 'fred'")
                        db.execute("ALTER TABLE macro_vintage ADD COLUMN vintage TEXT")
                    task_columns = {row[1] for row in db.execute("PRAGMA table_info(research_agent_task)")}
                    if "request" not in task_columns:
                        db.execute("ALTER TABLE research_agent_task ADD COLUMN request TEXT")
                    if "priority" not in task_columns:
                        db.execute("ALTER TABLE research_agent_task ADD COLUMN priority INTEGER NOT NULL DEFAULT 50")
                    if "attempts" not in task_columns:
                        db.execute("ALTER TABLE research_agent_task ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
                    if "available_at" not in task_columns:
                        db.execute("ALTER TABLE research_agent_task ADD COLUMN available_at TEXT")
                    if "lease_until" not in task_columns:
                        db.execute("ALTER TABLE research_agent_task ADD COLUMN lease_until TEXT")
                    if "worker_id" not in task_columns:
                        db.execute("ALTER TABLE research_agent_task ADD COLUMN worker_id TEXT")
                    if "isolated" not in task_columns:
                        db.execute("ALTER TABLE research_agent_task ADD COLUMN isolated INTEGER NOT NULL DEFAULT 0")
                    pending_columns = {row[1] for row in db.execute("PRAGMA table_info(research_agent_pending)")}
                    if "first_seen" not in pending_columns:
                        db.execute("ALTER TABLE research_agent_pending ADD COLUMN first_seen TEXT")
                        db.execute("UPDATE research_agent_pending SET first_seen=observed")
                    control_columns = {row[1] for row in db.execute("PRAGMA table_info(research_agent_control)")}
                    if "acp_route" not in control_columns:
                        db.execute("ALTER TABLE research_agent_control ADD COLUMN acp_route TEXT")
                    if "article_seq" not in control_columns:
                        db.execute("ALTER TABLE research_agent_control ADD COLUMN article_seq INTEGER NOT NULL DEFAULT 0")
                    # Create this index only after legacy archives have received
                    # the priority column. SQLite evaluates CREATE INDEX before
                    # the migration block when it is part of the schema script.
                    db.execute("""CREATE INDEX IF NOT EXISTS research_agent_task_queue
                                 ON research_agent_task(status, priority DESC, available_at, created, id)""")
                    version, = db.execute("PRAGMA user_version").fetchone()
                    if version == 0:
                        reports = db.execute("""
                            SELECT sources, created FROM research_report WHERE json_array_length(sources, '$.macro') > 0
                            ORDER BY created, rowid
                        """)
                        for data, created in reports:
                            _archive_macro(db, SourceBatch.model_validate_json(data), datetime.fromisoformat(created))
                    if version < 2:
                        _migrate_rolling_schedules(db)
                        db.execute("PRAGMA user_version = 2")
            finally:
                if self.keeper is None:
                    db.close()
            self.initialized = True

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if not self.initialized:
            self._initialize()
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    def save_cpi_release(self, release: Release, fetched_at: datetime) -> None:
        with self.connect() as db:
            cpi_archive.save_release(db, release, fetched_at)

    def _pre_cpi_archive(self, db: sqlite3.Connection) -> bool:
        # Read-only restores cannot run the additive migration. Check each connection
        # so an existing reader can see a later upgrade. A partial schema is an error.
        return self.read_only and db.execute("""
            SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_report'
            AND NOT EXISTS (
                SELECT 1 FROM sqlite_master WHERE type='table' AND
                    (name GLOB 'macro_release*' OR name GLOB 'cpi_*'
                     OR name IN ('macro_expectation_snapshot', 'macro_sync_state', 'macro_value_conflict'))
            )
        """).fetchone() is not None

    def cpi_releases(self, cutoff: datetime | None = None, *, operated: bool = False) -> list[Release]:
        with self.connect() as db:
            if self._pre_cpi_archive(db):
                return []
            return cpi_archive.releases(db, cutoff, operated=operated)

    def save_cpi_snapshot(self, snapshot: Snapshot) -> bool:
        with self.connect() as db:
            return db.execute("""
                INSERT INTO macro_expectation_snapshot
                    (id,release_id,metric,kind,provider,value_pp,period_months,seasonality,published_at,
                     captured_at,known_at,time_precision,quality,source_url,raw_hash,source_record_id,evidence_note,data)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING
            """, (snapshot.id, snapshot.release_id, snapshot.metric, snapshot.kind, snapshot.provider,
                  str(snapshot.value_pp) if snapshot.value_pp is not None else None, *cpi_archive.basis(snapshot.metric),
                  cpi_archive.timestamp(snapshot.published_at), _iso(snapshot.captured_at),
                  cpi_archive.timestamp(snapshot.known_at), snapshot.time_precision, snapshot.quality,
                  snapshot.source_url, snapshot.raw_hash, snapshot.source_record_id, snapshot.evidence_note,
                  snapshot.model_dump_json())).rowcount == 1

    def cpi_snapshots(self, release_id: str) -> list[Snapshot]:
        with self.connect() as db:
            if self._pre_cpi_archive(db):
                return []
            return [Snapshot.model_validate_json(data) for data, in db.execute(
                "SELECT data FROM macro_expectation_snapshot WHERE release_id=? ORDER BY rowid", (release_id,))]

    def calendar_before(self, instant: datetime) -> tuple[str, datetime, list[CalendarRelease]] | None:
        """Use only a report actually completed before this event. Older plans may have been withdrawn."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT r.id, json_extract(u.data,'$.completedAt'), json_extract(r.sources,'$.calendar')
                FROM research_report r JOIN research_run u ON u.id=r.id
                WHERE r.created>=? AND r.created<? AND u.status='completed'
                ORDER BY r.created DESC
            """, (_iso(instant - timedelta(days=46)), _iso(instant)))
            for report_id, completed, calendar in rows:
                if completed and (archived := datetime.fromisoformat(completed)) < instant:
                    return report_id, archived, TypeAdapter(list[CalendarRelease]).validate_json(calendar or "[]")
        return None

    def cpi_providers(self) -> list[str]:
        with self.connect() as db:
            if self._pre_cpi_archive(db):
                return []
            return [name for name, in db.execute("SELECT DISTINCT provider FROM macro_expectation_snapshot ORDER BY provider")]

    def save_cpi_state(self, state: CpiSourceStatus) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO macro_sync_state VALUES (?,?) ON CONFLICT(source) DO UPDATE SET data=excluded.data",
                       (state.source, state.model_dump_json()))

    def cpi_state(self, source: str) -> CpiSourceStatus | None:
        with self.connect() as db:
            if self._pre_cpi_archive(db):
                return None
            row = db.execute("SELECT data FROM macro_sync_state WHERE source=?", (source,)).fetchone()
            return CpiSourceStatus.model_validate_json(row[0]) if row else None

    def watched_instruments(self) -> list[str]:
        with self.connect() as db:
            return [instrument_id for (instrument_id,) in db.execute("SELECT instrument_id FROM research_watchlist ORDER BY rowid")]

    def added_instruments(self) -> list[Instrument]:
        with self.connect() as db:
            return [Instrument.model_validate_json(row[0]) for row in db.execute("SELECT data FROM research_listing ORDER BY rowid")]

    def save_instrument(self, item: Instrument) -> Instrument:
        with self.connect() as db:
            db.execute("INSERT INTO research_listing VALUES (?, ?) ON CONFLICT(instrument_id) DO NOTHING",
                       (item.id, item.model_dump_json()))
            saved, = db.execute("SELECT data FROM research_listing WHERE instrument_id = ?", (item.id,)).fetchone()
            return Instrument.model_validate_json(saved)

    def feed_preferences(self) -> dict[str, list[str]]:
        with self.connect() as db:
            return {feed: loads(vendors) for feed, vendors in db.execute("SELECT feed, vendors FROM research_feed_preference")}

    def autopilot_preferences(self) -> tuple[int, dict | None]:
        with self.connect() as db:
            row = db.execute("SELECT revision, data FROM autopilot_preferences WHERE id = 1").fetchone()
        return (int(row[0]), loads(row[1])) if row else (0, None)

    def save_autopilot_preferences(self, data: dict, revision: int) -> int:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM autopilot_preferences WHERE id = 1").fetchone()
            current = int(row[0]) if row else 0
            if revision != current:
                raise ResearchConflict("autopilot_preferences_changed")
            next_revision = current + 1
            db.execute("""INSERT INTO autopilot_preferences(id, revision, data) VALUES (1, ?, ?)
                         ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, data=excluded.data""",
                       (next_revision, dumps(data)))
        return next_revision

    def save_push_subscription(self, data: dict) -> str:
        endpoint = str(data["endpoint"])
        subscription_id = sha256(endpoint.encode()).hexdigest()
        now = _iso(datetime.now(UTC))
        with self.connect() as db:
            db.execute("""INSERT INTO autopilot_push_subscription
                (id, endpoint, data, created, updated, last_error, last_sent)
                VALUES (?, ?, ?, ?, ?, NULL, NULL)
                ON CONFLICT(endpoint) DO UPDATE SET data=excluded.data, updated=excluded.updated, last_error=NULL
            """, (subscription_id, endpoint, dumps(data), now, now))
        return subscription_id

    def push_subscriptions(self) -> list[dict]:
        with self.connect() as db:
            return [loads(row[0]) for row in db.execute("SELECT data FROM autopilot_push_subscription ORDER BY created")]

    def push_registration(self, endpoint: str, keys: dict[str, str]) -> tuple[bool, bool]:
        """Check this browser without mutating delivery history or exposing other endpoints."""
        with self.connect() as db:
            row = db.execute(
                "SELECT data, last_error FROM autopilot_push_subscription WHERE endpoint = ?", (endpoint,),
            ).fetchone()
        if row is None or loads(row[0]).get("keys") != keys:
            return False, False
        return True, row[1] is not None

    def push_subscription_count(self) -> int:
        with self.connect() as db:
            return int(db.execute("SELECT count(*) FROM autopilot_push_subscription").fetchone()[0])

    def push_subscription_status(self) -> dict[str, object]:
        with self.connect() as db:
            count, failed_count, last_sent, last_error, updated = db.execute(
                """SELECT count(*), sum(last_error IS NOT NULL), max(last_sent), max(last_error), max(updated)
                   FROM autopilot_push_subscription"""
            ).fetchone()
        return {
            "subscriptionCount": int(count or 0),
            "failedCount": int(failed_count or 0),
            "lastSentAt": last_sent,
            "lastError": last_error,
            "updatedAt": updated,
        }

    def purge_failed_push_subscriptions(self) -> int:
        """Remove endpoints previously rejected as permanently gone by a push provider."""
        with self.connect() as db:
            return db.execute(
                """DELETE FROM autopilot_push_subscription
                   WHERE last_error LIKE '%404%' OR last_error LIKE '%410%'"""
            ).rowcount

    def delete_push_subscription(self, endpoint: str) -> bool:
        with self.connect() as db:
            return db.execute("DELETE FROM autopilot_push_subscription WHERE endpoint = ?", (endpoint,)).rowcount == 1

    def mark_push_subscription(self, subscription_id: str, error: str | None) -> None:
        with self.connect() as db:
            if error is None:
                db.execute("UPDATE autopilot_push_subscription SET last_error=NULL, last_sent=?, updated=? WHERE id=?",
                           (_iso(datetime.now(UTC)), _iso(datetime.now(UTC)), subscription_id))
            else:
                db.execute("UPDATE autopilot_push_subscription SET last_error=?, updated=? WHERE id=?",
                           (error, _iso(datetime.now(UTC)), subscription_id))

    def push_event_seen(self, fingerprint: str) -> bool:
        with self.connect() as db:
            return db.execute("SELECT 1 FROM autopilot_push_event WHERE fingerprint=?", (fingerprint,)).fetchone() is not None

    def record_push_event(self, fingerprint: str) -> None:
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO autopilot_push_event(fingerprint, created) VALUES (?, ?)",
                       (fingerprint, _iso(datetime.now(UTC))))

    def save_feed_preference(self, feed: str, vendors: list[str] | None, previous: list[str] | None) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT vendors FROM research_feed_preference WHERE feed = ?", (feed,)).fetchone()
            if (loads(row[0]) if row else None) != previous:
                raise ResearchConflict("feed_order_changed")
            if vendors is None:
                db.execute("DELETE FROM research_feed_preference WHERE feed = ?", (feed,))
            else:
                db.execute("""
                    INSERT INTO research_feed_preference VALUES (?, ?)
                    ON CONFLICT(feed) DO UPDATE SET vendors = excluded.vendors
                """, (feed, dumps(vendors)))

    def follow_instrument(self, instrument_id: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO research_watchlist VALUES (?) ON CONFLICT(instrument_id) DO NOTHING", (instrument_id,))

    def unfollow_instrument(self, instrument_id: str) -> bool:
        with self.connect() as db:
            return db.execute("DELETE FROM research_watchlist WHERE instrument_id = ?", (instrument_id,)).rowcount == 1

    def latest_watch_events(self, instruments: list[str]) -> dict[str, FinancialEvent]:
        with self.connect() as db:
            rows = db.execute("""
                WITH ranked AS (
                    SELECT e.rowid AS event_row, asset.value AS instrument, row_number() OVER (
                        PARTITION BY asset.value ORDER BY e.published DESC, e.rowid DESC
                    ) AS position
                    FROM financial_event e, json_each(e.data, '$.instruments') asset
                    WHERE asset.value IN (SELECT value FROM json_each(?))
                )
                SELECT r.instrument, e.data FROM ranked r JOIN financial_event e ON e.rowid = r.event_row
                WHERE r.position = 1
            """, (dumps(instruments),))
            return {asset: FinancialEvent.model_validate_json(data) for asset, data in rows}

    def calendar_subscriptions(self) -> list[CalendarSubscription]:
        with self.connect() as db:
            return _calendar_subscriptions(db)

    def save_calendar_subscriptions(self, subscriptions: Collection[CalendarSubscription], revision: str) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if calendar_revision(_calendar_subscriptions(db)) != revision:
                raise ResearchConflict("calendar_subscriptions_changed")
            db.execute("DELETE FROM research_calendar_subscription")
            db.executemany("INSERT INTO research_calendar_subscription VALUES (?, ?)",
                           ((index, subscription.model_dump_json()) for index, subscription in enumerate(subscriptions)))

    def claim(self, period: ResearchPeriod, now: datetime, task: Monitor | None, next_at: datetime | None,
              *, bootstrap: bool = False) -> StoredRun:
        attempt = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if bootstrap:
                # Claim the first publication exactly as we would a scheduled
                # run. A second server or a manual run can have published first.
                if db.execute("SELECT 1 FROM research_report LIMIT 1").fetchone():
                    raise ResearchConflict("initial_report_exists")
                prior = _row(db.execute("""
                    SELECT data FROM research_run WHERE status='failed' AND task_id IS NULL
                    AND CASE WHEN json_valid(data) THEN json_extract(data,'$.bootstrap') = 1 END
                    ORDER BY started DESC, rowid DESC LIMIT 1
                """).fetchone(), StoredRun)
                if prior and prior.completedAt:
                    delay = min(900, 30 * 2 ** min(5, max(0, prior.retryAttempt)))
                    if now < prior.completedAt + timedelta(seconds=delay):
                        raise ResearchConflict("initial_report_backoff")
                    attempt = prior.retryAttempt + 1
            _expire_runs(db, now)
            if db.execute("SELECT 1 FROM research_run WHERE status = 'running' LIMIT 1").fetchone():
                raise ResearchConflict("research_running")
            if task and next_at is not None:
                current = _row(db.execute(MONITOR_SELECT + "WHERE m.id = ? AND m.revision = ? AND m.enabled = 1",
                                          (task.id, task.revision)).fetchone(), Monitor)
                if current is None or (current.nextRunAt, current.nextRetryAt) != (task.nextRunAt, task.nextRetryAt):
                    raise ResearchConflict("monitor_changed")
                if current.nextRunAt <= now:
                    current.nextRunAt = next_at
                elif current.nextRetryAt is not None and current.nextRetryAt <= now:
                    attempt = current.retryCount + 1
                    if current.polymarketTracking and current.polymarketTracking.mode == "rolling_hour":
                        current.nextRunAt = min(current.nextRunAt, next_at)
                else:
                    raise ResearchConflict("monitor_changed")
                current.lastRunAt = now
                current.retryCount = attempt
                current.nextRetryAt = None
                db.execute("UPDATE monitor_rule SET next_run = ?, data = ? WHERE id = ?",
                           (_iso(current.nextRunAt), current.model_dump_json(exclude=MONITOR_RECOVERY_FIELDS), current.id))
                _save_monitor_recovery(db, current)
            run = StoredRun(id=uuid4().hex, period=period, taskId=task.id if task else None, startedAt=now,
                            monitorRevision=task.revision if task else None, scheduled=next_at is not None,
                            retryAttempt=attempt, bootstrap=bootstrap)
            db.execute("INSERT INTO research_run VALUES (?, ?, ?, ?, ?)",
                       (run.id, run.taskId, _iso(now), run.status, run.model_dump_json()))
        return run

    def finish(
        self, run: StoredRun, now: datetime, *, report: ResearchReport | None = None,
        snapshots: dict[str, Overview] | None = None, batch: SourceBatch | None = None,
        events: list[StoredFinancialEvent] | None = None, event_analyses: dict[str, StoredEventAnalysis] | None = None,
        evaluations: list[PredictionEvaluation] | None = None,
        observation: ProbabilityObservation | None = None,
        notifications: list[tuple[str, str, str, str]] | None = None,
        quality: list[dict] | None = None,
        status: str = "completed", reason: str | None = None,
    ) -> None:
        with self.connect() as db:
            _complete_run(db, run, now, status, reason, report.createdAt if report else None)
            if observation is not None:
                series, mark = observation.series, observation.mark
                if observation.tracked and db.execute("SELECT 1 FROM monitor_rule WHERE id = ? AND revision = ?",
                                                      (series, run.monitorRevision)).fetchone() is None:
                    raise ResearchConflict("monitor_changed")
                db.execute("""
                    INSERT INTO prediction_observation VALUES (?, ?, ?) ON CONFLICT(series, mark_id) DO UPDATE SET
                    data = excluded.data
                """, (series, mark.id, mark.model_dump_json()))
                if observation.window is not None:
                    db.execute("""
                        INSERT INTO prediction_window VALUES (?, ?, ?) ON CONFLICT(series, mark_id) DO UPDATE SET
                        data = excluded.data
                    """, (series, mark.id, observation.window.model_dump_json()))
                _archive_evidence(db, [observation.evidence])
            if report is not None and batch is not None:
                db.execute("INSERT INTO research_report VALUES (?, ?, ?, ?, ?)",
                           (report.id, report.period, _iso(report.createdAt),
                            report.model_dump_json(exclude={"createdPhase"}), batch.model_dump_json()))
                if quality is not None:
                    db.execute("INSERT INTO research_quality VALUES (?, ?)", (report.id, dumps(quality)))
                if notifications:
                    available = _iso(now)
                    db.executemany("""
                        INSERT INTO research_delivery (signal_id, channel_id, channel, body, report_id, next_attempt)
                        VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(signal_id, channel_id) DO NOTHING
                    """, ((signal, channel_id, channel, body, report.id, available)
                          for signal, channel_id, channel, body in notifications))
                for instrument, snapshot in (snapshots or {}).items():
                    # 对外快照 ID 忽略获取时间，以便行情引用保持稳定。归档按完整观测区分版本。
                    serialized = snapshot.model_dump_json()
                    archive_id = sha256(serialized.encode()).hexdigest()
                    db.execute("INSERT OR IGNORE INTO market_snapshot VALUES (?, ?)", (archive_id, serialized))
                    db.execute("INSERT INTO report_snapshot VALUES (?, ?, ?, ?)", (report.id, instrument, archive_id, _iso(now)))
                _archive_evidence(db, report.evidence)
                _archive_macro(db, batch, report.createdAt)
                evaluate_alerts(db, report, snapshots or {}, checked_at=now)
                db.executemany("""
                    INSERT INTO financial_event VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                    published = excluded.published, data = excluded.data
                """, [(event.id, _iso(event.publishedAt), event.model_dump_json(exclude={"analysis"}))
                      for event in (events or [])])
                if event_analyses:
                    db.executemany("INSERT INTO financial_event_analysis VALUES (?, ?, ?)",
                                   [(event_id, analysis.revision, analysis.model_dump_json())
                                    for event_id, analysis in event_analyses.items()])
            db.executemany("INSERT OR IGNORE INTO prediction_evaluation VALUES (?, ?)",
                           [(evaluation.predictionId, evaluation.model_dump_json()) for evaluation in (evaluations or [])])

    def report(self, report_id: str) -> ResearchReport | None:
        with self.connect() as db:
            return _row(db.execute("SELECT data FROM research_report WHERE id = ?", (report_id,)).fetchone(), ResearchReport)

    def save_workspace_answer(self, answer: WorkspaceResult) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO workspace_answer VALUES (?, ?)", (answer.id, answer.model_dump_json()))

    def save_agent_task(
        self,
        task: AgentTaskResult,
        request: AgentTaskRequest | None = None,
        *,
        available_at: datetime | None = None,
        lease_until: datetime | None = None,
        worker_id: str | None = None,
        attempts: int | None = None,
        owner: str | None = None,
        lease_clock: Callable[[], datetime] | None = None,
        expected: tuple[str, int] | None = None,
        backoff: tuple[str, datetime, str] | None = None,
    ) -> bool:
        """A late worker or stale control request may never overwrite a newer claim."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT available_at, lease_until, worker_id, attempts, status FROM research_agent_task WHERE id = ?",
                (task.id,),
            ).fetchone()
            if owner is not None:
                # Read the clock after acquiring the write lock. A slow or
                # suspended worker must not revive an already expired lease.
                now = lease_clock() if lease_clock else datetime.now(UTC)
                if (not existing or existing[2] != owner or existing[4] != "running"
                        or existing[3] != task.attempts or not (expires := _task_timestamp(existing[1]))
                        or expires <= now or task.status == "running" and lease_until and lease_until <= now):
                    return False
            if expected is not None and (not existing or (existing[4], existing[3]) != expected):
                return False
            if expected is not None and task.status == "queued" and (task.retryBlocked or db.execute(
                f"SELECT 1 FROM research_agent_task WHERE id=? AND (isolated OR {_SUPERSEDED})", (task.id,),
            ).fetchone()):
                return False
            if existing:
                if available_at is None:
                    available_at = _task_timestamp(existing[0])
                if lease_until is None and task.status == "running":
                    lease_until = _task_timestamp(existing[1])
                if worker_id is None and task.status == "running":
                    worker_id = existing[2]
                if attempts is None:
                    attempts = existing[3]
            attempts = task.attempts if attempts is None else attempts
            if task.status in {"queued", *TERMINAL_TASK_STATUSES}:
                lease_until = None
                worker_id = None
            db.execute("""
                INSERT INTO research_agent_task
                    (id, created, status, data, request, priority, attempts, available_at, lease_until, worker_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET created = excluded.created,
                    status = excluded.status, data = excluded.data,
                    request = coalesce(excluded.request, research_agent_task.request),
                    priority = excluded.priority, attempts = excluded.attempts,
                    available_at = excluded.available_at, lease_until = excluded.lease_until,
                    worker_id = excluded.worker_id
            """, (
                task.id, _iso(task.createdAt), task.status, task.model_dump_json(),
                request.model_dump_json() if request is not None else None, task.priority, attempts,
                _iso(available_at) if available_at else None, _iso(lease_until) if lease_until else None, worker_id,
            ))

            if backoff:
                service, until, reason = backoff
                self._defer_service(db, service, until, reason)
            return True

    @staticmethod
    def _defer_service(db, service: str, until: datetime, reason: str) -> None:
        db.execute("""
            INSERT INTO research_agent_backoff(service,until,reason) VALUES(?,?,?)
            ON CONFLICT(service) DO UPDATE SET until=excluded.until,reason=excluded.reason
            WHERE excluded.until > research_agent_backoff.until
        """, (service, _iso(until), reason))

    def model_backoff(self, model, now: datetime) -> ModelCooldown | None:
        if self.read_only:
            return None
        with self.connect() as db:
            row = db.execute("SELECT until,reason FROM research_agent_backoff WHERE service=? AND until>?",
                             (service_id(model), _iso(now))).fetchone()
        return ModelCooldown(until=row[0], reason=row[1]) if row else None

    def model_cooldown(self, model, now: datetime) -> datetime | None:
        backoff = self.model_backoff(model, now)
        return backoff.until if backoff else None

    def record_model_failure(self, model, now: datetime, error: ModelReadError) -> ModelCooldown | None:
        # Bad citations or malformed prose are specific to the task. Only
        # service failures should hold other automatic consumers.
        if self.read_only or error.context_exceeded or error.status not in ("http_error", "timeout", "connection_failed"):
            return
        failure, _ = model_failure(error)
        delay = max(failure.retryAfterSeconds, 30 if failure.retryable else 300)
        with self.connect() as db:
            self._defer_service(db, service_id(model), now + timedelta(seconds=delay), failure.code)
        return self.model_backoff(model, now)

    def renew_agent_lease(self, task_id: str, owner: str, attempt: int, until: datetime, *,
                          lease_clock: Callable[[], datetime] | None = None) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = lease_clock() if lease_clock else datetime.now(UTC)
            if until <= now:
                return False
            return bool(db.execute(f"""
                UPDATE research_agent_task SET lease_until=?
                WHERE id=? AND status='running' AND worker_id=? AND attempts=? AND {_LEASE_TIME} AND lease_until>?
            """, (_iso(until), task_id, owner, attempt, _iso(now))).rowcount)

    def claim_next_agent_task(
        self, worker_id: str, now: datetime, lease_until: datetime, automatic: str | None = None,
        service: str | None = None, max_running: int | None = None, review_service: str | None = None,
    ) -> tuple[AgentTaskResult, AgentTaskRequest] | None:
        """Atomically recover expired leases and claim the highest-priority due task."""
        now_value = _iso(now)
        # Avoid taking a write lock during the idle polling interval. This matters for
        # the shared in-memory store used by local tests and keeps regular reads smooth.
        # Recheck pause and ACP consent under the same write lock as the claim.
        eligible = """(
            NOT EXISTS (SELECT 1 FROM research_agent_origin WHERE task_id=research_agent_task.id)
            OR EXISTS (SELECT 1 FROM research_agent_control WHERE id=1 AND paused=0
                       AND (?='local_model' OR (?='acp' AND allow_acp=1 AND acp_route=?))
                       AND NOT EXISTS (SELECT 1 FROM research_agent_backoff WHERE service IN (?, ?) AND until>?))
        )"""
        def busy(db):
            return max_running is not None and db.execute(f"""
                SELECT count(*) FROM research_agent_task WHERE status='running' AND lease_until>? AND {_LEASE_TIME}
            """, (now_value,)).fetchone()[0] >= max_running

        with self.connect() as db:
            if busy(db):
                return None
            candidate = db.execute(f"""
                SELECT 1 FROM research_agent_task
                WHERE (status = 'queued' AND {_DUE_TASK} AND {eligible})
                   OR (status = 'running' AND {_EXPIRED_TASK})
                LIMIT 1
            """, (now_value, automatic, automatic, service, service, review_service, now_value, now_value)).fetchone()
        if candidate is None:
            return None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _requeue_running(db, now, expired=True)
            # A second process may have claimed the last slot during the lock upgrade.
            if busy(db):
                return None
            # Isolate broken requests in small batches so a malformed high-priority
            # row cannot kill a worker or starve healthy tasks behind it.
            for _ in range(16):
                row = db.execute(f"""
                    SELECT id, data, request, attempts, available_at FROM research_agent_task
                    WHERE status = 'queued' AND {_DUE_TASK} AND {eligible}
                    ORDER BY priority DESC, created, id LIMIT 1
                """, (now_value, automatic, automatic, service, service, review_service, now_value)).fetchone()
                if row is None:
                    return None
                task_id, data, request_data, attempts, available = row
                origin = db.execute("SELECT topic,report_id FROM research_agent_origin WHERE task_id=?",
                                    (task_id,)).fetchone()
                try:
                    state = AgentTaskResult.model_validate_json(data)
                    request = (AgentTaskRequest.model_validate_json(request_data) if request_data is not None else
                               AgentTaskRequest(question=state.question, priority=state.priority, template=state.template))
                    if (state.id != task_id or state.status != "queued" or state.retryBlocked
                            or state.archiveWarnings or state.archiveCorrections or state.evidenceNumbers
                            or type(attempts) is not int or attempts != state.attempts or attempts >= 2**63 - 1
                            or available is not None and _task_timestamp(available) is None
                            or state.question != request.question or state.template != request.template
                            or bool(state.origin) != bool(origin)
                            or origin and ((state.origin.topic, state.origin.reportId) != tuple(origin)
                                           or request.scopes != ["public"] or request_data is None)):
                        raise ValueError
                except (TypeError, ValueError):
                    _isolate_agent_task(db, task_id)
                    continue
                if _expire_queued(db, state, now):
                    continue
                # The old conclusion and waiting notice belong to the previous attempt.
                # Keep only explicit recovery notes, never an unverified draft.
                state = state.model_copy(update={
                    "status": "running", "attempts": attempts + 1, "nextRetryAt": None, "failure": None,
                    "waitingForEvidence": False,
                    "rounds": 0, "toolCalls": 0, "steps": [], "evidence": [], "reviews": [],
                    "reading": None, "tracking": None, "comparison": None, "priorOutcomes": None, "eventWindows": [],
                    "crossChecks": [], "metricChecks": [],
                    "limitations": [line for line in state.limitations if line == _RECOVERY_NOTICE],
                })
                db.execute("""
                    UPDATE research_agent_task
                    SET status = 'running', data = ?, attempts = ?, available_at = NULL,
                        lease_until = ?, worker_id = ?
                    WHERE id = ? AND status = 'queued'
                """, (state.model_dump_json(), state.attempts, _iso(lease_until), worker_id, task_id))
                return state, request
            return None

    def release_agent_leases(self, worker_id: str, now: datetime) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _requeue_running(db, now, owner=worker_id)

    def recover_unleased_agent_tasks(self, now: datetime) -> list[AgentTaskResult]:
        """Recover legacy running rows that predate durable worker leases."""
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                return _requeue_running(db, now)
        except sqlite3.DatabaseError:
            return []

    def _legacy_task_fields(self, db) -> set[str] | None:
        """Writable stores migrate before use. Inspect older read-only backups in place."""
        if not self.read_only:
            return None
        return {column[1] for column in db.execute("PRAGMA table_info(research_agent_task)")}

    def _agent_columns(self, db, *, latest=False) -> str | None:
        # A legacy archive can be inspected without migrating its schema. The
        # origin index, when present, is authoritative for the report binding.
        fields = self._legacy_task_fields(db)
        if fields is not None and not {"id", "created", "status", "data"} <= fields:
            return None
        legacy = fields is not None and "isolated" not in fields
        # Validate the complete transcript, including model identities and
        # tool rounds, before building a compact API view.
        guard = "" if legacy else "isolated=0 AND "
        newer = "0" if self.read_only or latest else _SUPERSEDED
        identity = "NULL,NULL" if legacy else """
            (SELECT topic FROM research_agent_origin WHERE task_id=research_agent_task.id),
            (SELECT report_id FROM research_agent_origin WHERE task_id=research_agent_task.id)"""
        return f"id,created,status,CASE WHEN {guard}json_valid(data) THEN data END,{newer},{identity}"

    def agent_task(self, task_id: str) -> AgentTaskResult | None:
        for attempt in range(3):
            try:
                with self.connect() as db:
                    columns = self._agent_columns(db)
                    if columns is None:
                        return None
                    row = db.execute(f"SELECT {columns} FROM research_agent_task WHERE id=?",
                                     (task_id,)).fetchone()
                    return _agent_view(row) if row else None
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 2:
                    return None
                time.sleep(0.01)
            except sqlite3.DatabaseError:
                return None

    def agent_task_request(self, task_id: str) -> AgentTaskRequest | None:
        with self.connect() as db:
            guard = " AND isolated=0"
            fields = self._legacy_task_fields(db)
            if fields is not None:
                if "request" not in fields:
                    return None
                if "isolated" not in fields:
                    guard = ""
            row = db.execute(f"SELECT request FROM research_agent_task WHERE id=?{guard}", (task_id,)).fetchone()
            if row is None:
                raise ValueError("agent_request_unavailable")
            return None if row[0] is None else AgentTaskRequest.model_validate_json(row[0])

    def agent_tasks(self, status: str | None = None, limit: int = 40, *, compact: bool = False) -> list[AgentTaskResult]:
        limit = min(max(limit, 1), 100)
        where = "WHERE status = ?" if status is not None else ""
        with self.connect() as db:
            columns = self._agent_columns(db)
            if columns is None:
                return []
            rows = db.execute(f"""
                SELECT {columns} FROM research_agent_task {where} ORDER BY created DESC, id DESC
            """, (status,) if status is not None else ())
            # A row with neither a valid payload nor a usable timestamp cannot
            # be displayed. It must not consume a page slot ahead of healthy work.
            tasks = list(islice(filter(None, map(_agent_view, rows)), limit))
        if compact:
            for task in tasks:
                task.evidence = []
                task.reviews = []
                task.steps = []
                task.modelCalls = []
                task.priorOutcomes = None
        return tasks

    def latest_agent_finding(self) -> AgentTaskResult | None:
        with self.connect() as db:
            columns = self._agent_columns(db, latest=True)
            if columns is None:
                return None
            rows = db.execute(f"""
                SELECT {columns} FROM research_agent_task
                WHERE status='completed' AND CASE WHEN json_valid(data) THEN json_array_length(data,'$.reading.summary')>0 END
                ORDER BY created DESC, id DESC
            """)
            result = next((task for task in map(_agent_view, rows) if task and task.status == "completed"), None)
        if not result:
            return None
        result.reviews = []
        result.steps = []
        result.modelCalls = []
        result.priorOutcomes = None
        reading = result.reading
        if reading:
            refs = {ref for claim in [*reading.summary, *reading.risks, *reading.nextChecks, *reading.pendingJudgments]
                    for ref in claim.evidenceIds}
            result.evidenceNumbers = [n for n, item in enumerate(result.evidence, 1) if item.id in refs]
            result.evidence = [item for item in result.evidence if item.id in refs]
        return result

    def agent_task_metrics(self, now: datetime, concurrency: int) -> dict:
        counts = {}
        oldest = next_retry = None
        workers = 0
        with self.connect() as db:
            # Read-only backups can predate the queue, retries or leases.
            fields = self._legacy_task_fields(db)
            if fields is None or {"created", "status"} <= fields:
                counts = dict(db.execute("SELECT status, count(*) FROM research_agent_task GROUP BY status"))
                oldest = db.execute(
                    "SELECT min(created) FROM research_agent_task WHERE status = 'queued' AND julianday(created) IS NOT NULL"
                ).fetchone()[0]
            if fields is None or {"available_at", "status"} <= fields:
                next_retry = db.execute(
                    "SELECT min(available_at) FROM research_agent_task "
                    "WHERE status = 'queued' AND available_at > ? AND julianday(available_at) IS NOT NULL", (_iso(now),)
                ).fetchone()[0]
            if fields is None or {"worker_id", "status"} <= fields:
                workers = db.execute(
                    "SELECT count(DISTINCT worker_id) FROM research_agent_task "
                    "WHERE status = 'running' AND worker_id IS NOT NULL"
                ).fetchone()[0]
        metrics = {status: counts.get(status, 0) for status in (
            "queued", "running", "completed", "failed", "needs_review", "cancelled",
        )}
        metrics.update({
            "total": sum(counts.values()),
            "activeWorkers": workers or 0,
            "concurrency": concurrency,
            "oldestQueuedAt": _task_timestamp(oldest),
            "nextRetryAt": _task_timestamp(next_retry),
            "updatedAt": now,
        })
        return metrics

    def workspace_answer(self, answer_id: str) -> WorkspaceResult | None:
        with self.connect() as db:
            return _row(db.execute("SELECT data FROM workspace_answer WHERE id = ?", (answer_id,)).fetchone(), WorkspaceResult)

    def workspace_history(self, query: str, favorites: bool, offset: int, limit: int) -> AnswerPage:
        # Project summaries only. A favorite must never rewrite an answer or its archived citations.
        with self.connect() as db:
            rows = db.execute("""
                SELECT a.id, json_extract(a.data, '$.question'), json_extract(a.data, '$.reading.headline'),
                       json_extract(a.data, '$.createdAt'), json_extract(a.data, '$.method'),
                       json_array_length(a.data, '$.evidence'), f.answer_id IS NOT NULL
                FROM workspace_answer a LEFT JOIN workspace_favorite f ON a.id = f.answer_id
                WHERE (NOT ? OR f.answer_id IS NOT NULL) AND (? = '' OR
                    instr(lower(json_extract(a.data, '$.question')), lower(?)) OR
                    EXISTS (SELECT 1 FROM json_tree(a.data, '$.reading') AS r
                            WHERE r.key IN ('headline', 'text') AND instr(lower(r.atom), lower(?))) OR
                    EXISTS (SELECT 1 FROM json_tree(a.data, '$.tools') AS t
                            WHERE t.key IN ('title', 'text', 'summary') AND instr(lower(t.atom), lower(?))) OR
                    EXISTS (SELECT 1 FROM json_each(a.data, '$.plan.instruments') AS i
                            WHERE instr(lower(i.value), lower(?))))
                ORDER BY julianday(json_extract(a.data, '$.createdAt')) DESC, a.rowid DESC LIMIT ? OFFSET ?
            """, (favorites, query, query, query, query, query, limit + 1, offset)).fetchall()
        return AnswerPage(items=[
            AnswerSummary(id=id_, question=question, headline=headline, createdAt=created, method=method,
                          evidenceCount=count, favorite=favorite)
            for id_, question, headline, created, method, count, favorite in rows[:limit]
        ], hasMore=len(rows) > limit)

    def favorite_answer(self, answer_id: str, favorite: bool) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM workspace_answer WHERE id = ?", (answer_id,)).fetchone():
                return False
            if favorite:
                db.execute("INSERT OR IGNORE INTO workspace_favorite VALUES (?)", (answer_id,))
            else:
                db.execute("DELETE FROM workspace_favorite WHERE answer_id = ?", (answer_id,))
            return True

    def latest(
        self, period: ResearchPeriod | None = None, task_id: str | None = None, *, before: datetime | None = None,
    ) -> ResearchReport | None:
        with self.connect() as db:
            if task_id is not None:
                cutoff = _iso(before) if before else None
                return _row(db.execute("""
                    SELECT r.data FROM research_report r JOIN research_run u ON u.id = r.id
                    WHERE u.task_id = ? AND (? IS NULL OR r.created < ?) ORDER BY r.created DESC LIMIT 1
                """, (task_id, cutoff, cutoff)).fetchone(), ResearchReport)
            return _row(_latest_report_row(db, period, "data", before), ResearchReport)

    def latest_report_status(
        self, period: ResearchPeriod | None, now: datetime,
    ) -> tuple[str | None, list[MarketMark], ResearchPeriod | None]:
        # All periods share one writer. Read its lease and the published report together,
        # without renewing or cleaning up abandoned runs from a read-only request.
        with self.connect() as db:
            db.execute("BEGIN")
            row = _latest_report_row(db, period, "marks")
            active = _row(db.execute(
                "SELECT data FROM research_run WHERE status = 'running' AND started > ? LIMIT 1",
                (_iso(now - RUN_TIMEOUT),),
            ).fetchone(), StoredRun)
        return (row[0] if row else None, MARKS.validate_json(row[1]) if row else [], active.period if active else None)

    def probability_observation(self, series: str, mark_id: str) -> MarketMark | None:
        with self.connect() as db:
            return _row(db.execute("SELECT data FROM prediction_observation WHERE series = ? AND mark_id = ?",
                                   (series, mark_id)).fetchone(), MarketMark)

    def probability_window(self, series: str, mark_id: str) -> ProbabilityWindow | None:
        with self.connect() as db:
            return _row(db.execute("SELECT data FROM prediction_window WHERE series = ? AND mark_id = ?",
                                   (series, mark_id)).fetchone(), ProbabilityWindow)

    def claim_delivery(self, now: datetime, channels: tuple[str, ...]) -> tuple[str, str, str, str] | None:
        due = _iso(now)
        until = _iso(now + DELIVERY_LEASE)
        placeholders = ",".join("?" for _ in channels)
        with self.connect() as db:
            row = db.execute(f"""
                UPDATE research_delivery SET claim_until = ?, attempts = attempts + 1 WHERE rowid = (
                    SELECT rowid FROM research_delivery WHERE next_attempt <= ? AND (claim_until IS NULL OR claim_until <= ?)
                    AND channel_id IN ({placeholders}) ORDER BY next_attempt, rowid LIMIT 1
                ) RETURNING signal_id, channel_id, body
            """, (until, due, due, *channels)).fetchone()
            return (*row, until) if row else None

    def finish_delivery(self, signal: str, channel: str, lease: str, now: datetime, sent: bool) -> None:
        status, next_at, sent_at = ("sent", None, _iso(now)) if sent else ("retry", _iso(now + RETRY_DELAY), None)
        with self.connect() as db:
            db.execute("""
                UPDATE research_delivery SET status = ?, next_attempt = ?, sent_at = ?, claim_until = NULL
                WHERE signal_id = ? AND channel_id = ? AND claim_until = ?
            """, (status, next_at, sent_at, signal, channel, lease))

    def macro_updates(self, series: str, *, before: datetime | None = None) -> list[tuple[str, str, datetime]]:
        cutoff = _iso(before) if before else None
        with self.connect() as db:
            rows = db.execute("""
                SELECT json_extract(e.data, '$.title'), v.period, v.value, json_extract(e.data, '$.unit'), v.evidence_id, v.observed
                FROM macro_vintage v JOIN research_evidence e ON e.id = v.evidence_id
                WHERE v.series = ? AND v.evidence_id IS NOT NULL AND (? IS NULL OR v.observed < ?)
                ORDER BY v.observed DESC, v.period DESC LIMIT 400
            """, (series, cutoff, cutoff))
            return [(f"{title} · {period} · {value:g} {unit}", evidence_id, datetime.fromisoformat(observed))
                    for title, period, value, unit, evidence_id, observed in rows]

    def history(self, limit: int) -> list[ReportSummary]:
        return self.search_history(limit).items

    def search_history(self, limit: int, filters: ArchiveFilters = ArchiveFilters()) -> ArchivePage[ReportSummary]:
        conditions, params = [], []
        if filters.instrument:
            conditions.append("""
                (EXISTS (SELECT 1 FROM report_snapshot WHERE report_id = entry.id AND instrument_id = ?)
                 OR EXISTS (SELECT 1 FROM json_each(entry.data, '$.evidence') AS evidence
                            CROSS JOIN json_each(evidence.value, '$.instruments') AS instrument WHERE instrument.value = ?))
            """)
            params.extend((filters.instrument, filters.instrument))
        if filters.thesis:
            conditions.append("""
                EXISTS (SELECT 1 FROM json_each(entry.data, '$.theses') AS review
                        WHERE json_extract(review.value, '$.thesisId') = ?)
            """)
            params.append(filters.thesis)
        if filters.task:
            conditions.append("entry.id IN (SELECT id FROM research_run WHERE task_id = ?)")
            params.append(filters.task)
        with self.connect() as db:
            page = _archive_page(db, """
                SELECT entry.id, entry.created, entry.period, json_extract(entry.data, '$.reading.headline'),
                       json_extract(entry.data, '$.method'), json_extract(entry.data, '$.taskId'),
                       json_extract(entry.data, '$.modelDiagnostic')
                FROM research_report AS entry
            """, "created", limit, filters, conditions, params)
        reports = [
            ReportSummary(
                id=entry_id, createdAt=created, period=period, headline=headline, method=method, taskId=task,
                modelDiagnostic=ModelDiagnostic.model_validate_json(diagnostic) if diagnostic else None,
            )
            for entry_id, created, period, headline, method, task, diagnostic in page.items
        ]
        return ArchivePage(reports, page.previous, page.next)

    def runs(self, limit: int = 30) -> list[RunRecord]:
        with self.connect() as db:
            db.execute("BEGIN")
            runs = _rows(db.execute("SELECT data FROM research_run ORDER BY started DESC, rowid DESC LIMIT ?", (limit,)), RunRecord)
            if not runs:
                return runs
            by_id = {run.id: run for run in runs}
            placeholders = ",".join("?" for _ in by_id)
            rows = db.execute(f"""
                SELECT report_id, signal_id, channel_id, channel, status, attempts, next_attempt, sent_at
                FROM research_delivery WHERE report_id IN ({placeholders}) ORDER BY rowid
            """, tuple(by_id))
            for report_id, signal, channel_id, channel, status, attempts, next_at, sent_at in rows:
                by_id[report_id].deliveries.append(NotificationDelivery(
                    signalId=signal, channelId=channel_id, channel=channel, status=status, attempts=attempts,
                    nextAttemptAt=next_at, sentAt=sent_at,
                ))
            return runs

    def source_batch(self, report_id: str | None = None) -> SourceBatch:
        with self.connect() as db:
            if report_id is None:
                row = db.execute("SELECT sources FROM research_report ORDER BY created DESC LIMIT 1").fetchone()
            else:
                row = db.execute("SELECT sources FROM research_report WHERE id = ?", (report_id,)).fetchone()
            return _row(row, SourceBatch) or SourceBatch()

    def report_snapshot(self, report_id: str, instrument_id: str) -> Overview | None:
        with self.connect() as db:
            return _row(db.execute("""
                SELECT s.data FROM report_snapshot r JOIN market_snapshot s ON r.snapshot_id = s.id
                WHERE r.report_id = ? AND r.instrument_id = ?
            """, (report_id, instrument_id)).fetchone(), Overview)

    def snapshots(self, report_id: str, *, for_screen: bool = False) -> dict[str, Overview]:
        """Screen-only readers may share unmodified input. Other readers own their copies."""
        with self.connect() as db:
            query = db.execute("""
                SELECT s.data FROM report_snapshot r JOIN market_snapshot s ON r.snapshot_id = s.id WHERE r.report_id = ?
            """, (report_id,))
            decode = self._screen_snapshot if for_screen else Overview.model_validate_json
            return {snapshot.instrument.id: snapshot for snapshot in (decode(raw) for raw, in query)}

    def session_snapshot(
        self, instrument_id: str, source: str, day: date, available: datetime, now: datetime,
    ) -> Overview | None:
        """Find a complete-session candidate even if a later poll temporarily lost the close."""
        with self.connect() as db:
            row = db.execute("""
                SELECT s.id, s.data FROM report_snapshot r JOIN market_snapshot s ON s.id=r.snapshot_id
                WHERE r.instrument_id=? AND r.observed BETWEEN ? AND ? AND json_valid(s.data)
                  AND json_extract(s.data, '$.marketMeta.source')=?
                  AND json_extract(s.data, '$.marketMeta.status')='fresh'
                  AND json_extract(s.data, '$.bars[#-1].sessionDate')=?
                ORDER BY r.observed DESC, r.rowid DESC LIMIT 1
            """, (instrument_id, _iso(available), _iso(now), source, day.isoformat())).fetchone()
        if not row or not isinstance(row[1], str) or sha256(row[1].encode()).hexdigest() != row[0]:
            return None
        try:
            return Overview.model_validate_json(row[1])
        except ValueError:
            return None

    def snapshot(self, instrument_id: str, *, before: datetime | None = None) -> Overview | None:
        with self.connect() as db:
            db.execute("BEGIN")
            return self._snapshot(db, instrument_id, _iso(before) if before else None)

    def latest_snapshots(self, instruments: Collection[str]) -> dict[str, Overview]:
        """Read the newest usable archive per instrument in a single consistent view."""
        _, rows = self.board_snapshots(instruments, lambda snapshot: snapshot)
        return {key: row for key, row in rows.items() if row is not None}

    def board_snapshots[T](
        self, instruments: Collection[str], project: Callable[[Overview], T],
        known: dict[str, str] | None = None, benchmark: str | None = None,
    ) -> tuple[dict[str, str], dict[str, T | None]]:
        """Return changed inputs and their benchmark in a single consistent SQLite view."""
        if not instruments:
            return {}, {}
        with self.connect() as db:
            db.execute("BEGIN")
            # The storage ID covers the entire serialized observation, including
            # timestamps. The public snapshotId deliberately excludes fetchedAt.
            versions = {key: version for key, version in db.execute("""
                SELECT i.value, (
                    SELECT r.snapshot_id FROM report_snapshot r WHERE r.instrument_id = i.value
                    ORDER BY r.observed DESC, r.rowid DESC LIMIT 1
                ) FROM json_each(?) i
            """, (dumps(list(instruments)),)) if version}
            if known is None or (benchmark and known.get(benchmark) != versions.get(benchmark)):
                # Every relative comparison depends on the benchmark version.
                changed = list(instruments)
            else:
                changed = [key for key in instruments if versions.get(key) != known.get(key)]
                if not changed:
                    return versions, {}
                if benchmark and benchmark in versions:
                    changed.append(benchmark)
            # Include explicit absences so a deleted archive cannot leave an old price.
            result: dict[str, T | None] = dict.fromkeys(changed)
            rows = db.execute("""
                SELECT i.key, s.data FROM json_each(?) i JOIN market_snapshot s ON s.id = i.value
            """, (dumps({key: versions[key] for key in changed if key in versions}),))
            for instrument_id, raw in rows:
                latest = Overview.model_validate_json(raw)
                if latest.bars and latest.marketMeta.through and latest.marketMeta.status in ("fresh", "stale"):
                    result[instrument_id] = project(latest)
                else:
                    # A late backfill may change the fallback even if the newest
                    # observation is still unavailable. Re-check it on the next read.
                    versions[instrument_id] = ""
                    if fallback := self._snapshot(db, instrument_id):
                        result[instrument_id] = project(fallback)
            return versions, result

    @staticmethod
    def _snapshot(db: sqlite3.Connection, instrument_id: str, cutoff: str | None = None) -> Overview | None:
        query = """
            SELECT s.data FROM report_snapshot r JOIN market_snapshot s ON r.snapshot_id = s.id
            WHERE r.instrument_id = ? AND (? IS NULL OR r.observed < ?)
        """
        order = " ORDER BY r.observed DESC, r.rowid DESC LIMIT 1"
        params = (instrument_id, cutoff, cutoff)
        latest = _row(db.execute(query + order, params).fetchone(), Overview)
        if latest is None or (latest.bars and latest.marketMeta.through is not None
                              and latest.marketMeta.status in ("fresh", "stale")):
            return latest
        previous = _row(db.execute(query + """
            AND (json_extract(s.data, '$.marketMeta.source') = 'demo') = ?
            AND json_extract(s.data, '$.marketMeta.status') IN ('fresh', 'stale')
            AND json_extract(s.data, '$.marketMeta.through') IS NOT NULL
            AND json_array_length(s.data, '$.bars') > 0
        """ + order, (*params, latest.marketMeta.source == "demo")).fetchone(), Overview)
        if previous is None:
            return latest
        return previous.model_copy(update={"marketMeta": previous.marketMeta.model_copy(update={"status": "stale"})})

    def price_replay(
        self, snapshot: Overview, horizon: int, lookback: int, *, before: datetime | None = None, fee_bps_per_side: float = 0,
        split_date: date | None = None, point_in_time_only: bool = False,
    ) -> BacktestResult:
        cutoff = _iso(before) if before else None
        with self.connect() as db:
            rows = db.execute("""
                SELECT MIN(r.observed), s.data FROM report_snapshot r JOIN market_snapshot s ON r.snapshot_id = s.id
                WHERE r.instrument_id = ? AND json_extract(s.data, '$.marketMeta.source') = ?
                AND (? IS NULL OR r.observed < ?)
                GROUP BY r.snapshot_id ORDER BY MIN(r.observed), r.snapshot_id
            """, (snapshot.instrument.id, snapshot.marketMeta.source, cutoff, cutoff))
            archives = ((datetime.fromisoformat(observed), Overview.model_validate_json(data)) for observed, data in rows)
            return backtest_direction(snapshot, horizon, lookback, archives=archives, fee_bps_per_side=fee_bps_per_side,
                                      split_date=split_date, point_in_time_only=point_in_time_only)

    def save_evidence(self, items: list[EvidenceItem]) -> None:
        with self.connect() as db:
            _archive_evidence(db, items)

    def evidence(self, ids: list[str], *, report_id: str | None = None) -> list[EvidenceItem]:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self.connect() as db:
            if report_id is not None:
                return _rows(db.execute(f"""
                    SELECT item.value FROM research_report AS report, json_each(report.data, '$.evidence') AS item
                    WHERE report.id = ? AND json_extract(item.value, '$.id') IN ({placeholders})
                """, (report_id, *ids)), EvidenceItem)
            return _rows(db.execute(f"SELECT data FROM research_evidence WHERE id IN ({placeholders})", ids), EvidenceItem)

    def workspace_evidence_before(self, before: datetime) -> list[EvidenceItem]:
        with self.connect() as db:
            return _rows(db.execute("""
                SELECT data FROM (
                    SELECT member.value AS data, row_number() OVER (
                        PARTITION BY json_extract(member.value, '$.id') ORDER BY report.created DESC, report.rowid DESC
                    ) AS version
                    FROM research_report AS report CROSS JOIN json_each(report.data, '$.evidence') AS member
                    WHERE report.created < ?
                ) WHERE version = 1
            """, (_iso(before),)), EvidenceItem)

    def official_news(self, instrument: str) -> list[EvidenceItem]:
        with self.connect() as db:
            return _rows(db.execute("""
                SELECT data FROM research_evidence
                WHERE json_extract(data, '$.kind') = 'news' AND json_extract(data, '$.nature') = 'official'
                  AND json_extract(data, '$.source') != 'demo'
                  AND (coalesce(json_array_length(data, '$.instruments'), 0) = 0
                       OR EXISTS (SELECT 1 FROM json_each(data, '$.instruments') WHERE value = ?))
            """, (instrument,)), EvidenceItem)

    def event_candidates(self, news: list[EvidenceItem], archived: list[EvidenceItem]) -> list[StoredFinancialEvent]:
        published = [at for item in news if (at := news_available_at(item)) is not None]
        if not published:
            return []
        start, end = _iso(min(published) - EVENT_WINDOW), _iso(max(published) + EVENT_WINDOW)
        with self.connect() as db:
            candidates = _rows(db.execute("""
                SELECT data FROM financial_event WHERE published BETWEEN ? AND ? ORDER BY published DESC, id
            """, (start, end)), StoredFinancialEvent)
            nearby_ids = {item.id for event in candidates for item in event.evidence}
            missing_ids = [item.id for item in archived if item.id not in nearby_ids]
            nearby_filings = {archive for event in candidates for item in event.evidence if (archive := filing_archive(item))}
            missing_filings = {archive for item in news if (archive := filing_archive(item))} - nearby_filings
            if missing_ids or missing_filings:
                candidates.extend(_rows(db.execute("""
                    SELECT event.data FROM financial_event AS event
                    WHERE (event.published < ? OR event.published > ?) AND EXISTS (
                        SELECT 1 FROM json_each(event.data, '$.evidence') AS member
                        WHERE json_extract(member.value, '$.id') IN (SELECT value FROM json_each(?)) OR EXISTS (
                            SELECT 1 FROM json_each(?) AS filing
                            WHERE instr(json_extract(member.value, '$.url'), filing.value) = 1
                        )
                    ) ORDER BY event.published DESC, event.id
                """, (start, end, dumps(missing_ids), dumps(sorted(missing_filings)))), StoredFinancialEvent))
            return candidates

    def event_analyses(self, event_ids: list[str]) -> dict[str, StoredEventAnalysis]:
        if not event_ids:
            return {}
        with self.connect() as db:
            return self._event_analyses(db, event_ids)

    def _event_analyses(self, db: sqlite3.Connection, event_ids: list[str]) -> dict[str, StoredEventAnalysis]:
        if self.read_only and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'financial_event_analysis'"
        ).fetchone() is None:
            return {}
        rows = db.execute("""
            SELECT event.id, analysis.data FROM financial_event AS event
            JOIN financial_event_analysis AS analysis ON analysis.event_id = event.id AND analysis.revision = (
                SELECT MAX(revision) FROM financial_event_analysis WHERE event_id = event.id
            ) WHERE event.id IN (SELECT value FROM json_each(?))
        """, (dumps(event_ids),))
        return {event_id: StoredEventAnalysis.model_validate_json(data) for event_id, data in rows}

    def event(self, event_id: str) -> FinancialEvent | None:
        with self.connect() as db:
            db.execute("BEGIN")
            event = _row(db.execute("SELECT data FROM financial_event WHERE id = ?", (event_id,)).fetchone(), FinancialEvent)
            if event is None:
                return None
            analysis = self._event_analyses(db, [event_id]).get(event_id)
        return with_event_analysis(event, analysis, event_evidence_versions(event.evidence)) if analysis else event

    def events(self, limit: int = 100) -> list[FinancialEvent]:
        return self.search_events(limit).items

    def search_events(
        self, limit: int, filters: ArchiveFilters = ArchiveFilters(), *, q: str = "", nature: Nature | None = None,
        instruments: Collection[str] = (), thesis_ids: Collection[str] = (),
        published_after: datetime | None = None, published_through: datetime | None = None,
    ) -> ArchivePage[FinancialEvent]:
        conditions, params = [], []
        if published_after is not None:
            conditions.append("entry.published > ?")
            params.append(_iso(published_after))
        if published_through is not None:
            conditions.append("entry.published <= ?")
            params.append(_iso(published_through))
        if filters.instrument:
            conditions.append("EXISTS (SELECT 1 FROM json_each(entry.data, '$.instruments') WHERE value = ?)")
            params.append(filters.instrument)
        if filters.thesis:
            conditions.append("EXISTS (SELECT 1 FROM json_each(entry.data, '$.thesisIds') WHERE value = ?)")
            params.append(filters.thesis)
        if instruments or thesis_ids:
            conditions.append("""
                (EXISTS (SELECT 1 FROM json_each(entry.data, '$.instruments') WHERE value IN (SELECT value FROM json_each(?)))
                 OR EXISTS (SELECT 1 FROM json_each(entry.data, '$.thesisIds') WHERE value IN (SELECT value FROM json_each(?))))
            """)
            params.extend((dumps(sorted(instruments)), dumps(sorted(thesis_ids))))
        if filters.task:
            conditions.append("""
                entry.id IN (SELECT json_extract(event.value, '$.id') FROM research_run AS run
                             JOIN research_report AS report ON report.id = run.id
                             CROSS JOIN json_each(report.data, '$.events') AS event WHERE run.task_id = ?)
            """)
            params.append(filters.task)
        if nature:
            conditions.append("json_extract(entry.data, '$.nature') = ?")
            params.append(nature)
        search = q.strip().casefold()
        if search:
            conditions.append("""
                instr(casefold(json_extract(entry.data, '$.title') || ' ' ||
                      coalesce((SELECT group_concat(value, ' ') FROM json_each(entry.data, '$.topics')), '') || ' ' ||
                      coalesce((SELECT group_concat(value, ' ') FROM json_each(entry.data, '$.instruments')), '')), ?) > 0
            """)
            params.append(search)
        with self.connect() as db:
            if search:
                db.create_function("casefold", 1, str.casefold, deterministic=True)
            db.execute("BEGIN")
            page = _archive_page(db, "SELECT entry.id, entry.published, entry.data FROM financial_event AS entry",
                                 "published", limit, filters, conditions, params)
            events = [FinancialEvent.model_validate_json(data) for _, _, data in page.items]
            analyses = self._event_analyses(db, [event.id for event in events]) if events else {}
        events = [with_event_analysis(event, analysis, event_evidence_versions(event.evidence))
                  if (analysis := analyses.get(event.id)) else event for event in events]
        return ArchivePage(events, page.previous, page.next)

    def replay_evidence(
        self, instrument: Instrument, demo: bool, q: str, start: date | None, end: date | None,
    ) -> list[tuple[str, str, datetime]]:
        names = {instrument.id: instrument.name}
        selected: dict[str, tuple[datetime, str, str]] = {}
        search = q.strip().casefold()
        with self.connect() as db:
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            db.create_function("mentions_asset", 1, lambda title: bool(assets_for(title, names)), deterministic=True)
            rows = db.execute("""
                WITH versions(id, data) AS (
                    SELECT id, data FROM financial_event
                    UNION ALL
                    SELECT json_extract(event.value, '$.id'), event.value
                    FROM research_report AS report CROSS JOIN json_each(report.data, '$.events') AS event
                    WHERE :search <> ''
                )
                SELECT DISTINCT event.id, member.value
                FROM versions AS event CROSS JOIN json_each(event.data, '$.evidence') AS member
                WHERE (json_extract(member.value, '$.source') = 'demo') = :demo
                  AND (EXISTS (SELECT 1 FROM json_each(member.value, '$.instruments') WHERE value = :instrument)
                       OR (coalesce(json_array_length(member.value, '$.instruments'), 0) = 0
                           AND mentions_asset(json_extract(member.value, '$.title'))))
                  AND (:search = '' OR instr(casefold(json_extract(member.value, '$.title')), :search) > 0
                       OR EXISTS (SELECT 1 FROM json_each(event.data, '$.topics') WHERE instr(casefold(value), :search) > 0))
            """, {"demo": demo, "instrument": instrument.id, "search": search})
            for event_id, data in rows:
                item = EvidenceItem.model_validate_json(data)
                # A later member can introduce a topic to the event without changing earlier evidence.
                if search and not news_matches(item, search):
                    continue
                published = news_available_at(item)
                if published is None or item.observedAt is None:
                    continue
                candidate = (max(published, item.observedAt), item.id, item.title)
                if event_id not in selected or candidate < selected[event_id]:
                    selected[event_id] = candidate
        return [(title, evidence_id, at) for at, evidence_id, title in selected.values()
                if (start is None or start <= at.date()) and (end is None or at.date() <= end)]

    def theses(self) -> list[Thesis]:
        with self.connect() as db:
            return _rows(db.execute("SELECT data FROM research_thesis ORDER BY rowid DESC"), Thesis)

    def thesis(self, thesis_id: str) -> Thesis | None:
        with self.connect() as db:
            return _row(db.execute("SELECT data FROM research_thesis WHERE id = ?", (thesis_id,)).fetchone(), Thesis)

    def revisions(self, thesis_id: str) -> list[Thesis]:
        with self.connect() as db:
            return _rows(db.execute("SELECT data FROM thesis_revision WHERE thesis_id = ? ORDER BY revision DESC", (thesis_id,)), Thesis)

    def save_thesis(
        self, draft: ThesisDraft | ThesisEdit, now: datetime, thesis_id: str | None = None,
        *, decision: SavedCounterEvidenceDecision | None = None,
    ) -> Thesis:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = _row(db.execute("SELECT data FROM research_thesis WHERE id = ?", (thesis_id,)).fetchone(), Thesis)
            if thesis_id is not None and current is None:
                raise KeyError(thesis_id)
            if isinstance(draft, ThesisEdit) and (current is None or draft.revision != current.revision):
                raise ResearchConflict("thesis_changed")
            decisions = current.counterEvidenceDecisions if current else []
            if decision is not None:
                decisions = [decision, *(item for item in decisions if item.source != decision.source)]
            thesis = Thesis(**draft.model_dump(exclude={"revision", "counterEvidenceDecision"}), id=thesis_id or uuid4().hex,
                            revision=current.revision + 1 if current else 1,
                            createdAt=current.createdAt if current else now, updatedAt=now, counterEvidenceDecisions=decisions)
            data = thesis.model_dump_json()
            db.execute("""
                INSERT INTO research_thesis VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                revision = excluded.revision, data = excluded.data
            """, (thesis.id, thesis.revision, data))
            db.execute("INSERT INTO thesis_revision VALUES (?, ?, ?)", (thesis.id, thesis.revision, data))
        return thesis

    def monitors(self, due: datetime | None = None) -> list[Monitor]:
        with self.connect() as db:
            if due is not None:
                db.execute("BEGIN IMMEDIATE")
                _expire_runs(db, due)
                now = _iso(due)
                return _rows(db.execute(MONITOR_SELECT + """
                    WHERE m.enabled = 1 AND (m.next_run <= ? OR r.next_retry <= ?)
                    ORDER BY min(m.next_run, coalesce(r.next_retry, m.next_run)), m.rowid LIMIT 4
                """, (now, now)), Monitor)
            return _rows(db.execute(MONITOR_SELECT + "ORDER BY m.rowid"), Monitor)

    def monitor(self, monitor_id: str) -> Monitor | None:
        with self.connect() as db:
            return _row(db.execute(MONITOR_SELECT + "WHERE m.id = ?", (monitor_id,)).fetchone(), Monitor)

    def save_monitor(self, draft: MonitorDraft | MonitorEdit, next_at: datetime, monitor_id: str | None = None) -> Monitor:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = _row(db.execute(MONITOR_SELECT + "WHERE m.id = ?", (monitor_id,)).fetchone(), Monitor)
            if monitor_id is not None and current is None:
                raise KeyError(monitor_id)
            if isinstance(draft, MonitorEdit) and (current is None or draft.revision != current.revision):
                raise ResearchConflict("monitor_changed")
            fields = draft.model_dump(exclude={"revision"})
            if current is not None and "sourceClaim" not in draft.model_fields_set:
                fields["sourceClaim"] = current.sourceClaim
            monitor = Monitor(**fields, id=monitor_id or uuid4().hex,
                              revision=current.revision + 1 if current else 1, nextRunAt=next_at,
                              lastRunAt=current.lastRunAt if current else None, lastSuccessAt=current.lastSuccessAt if current else None)
            if current is not None and (current.polymarketTracking or monitor.polymarketTracking):
                settings = {"conditionId", "probabilityOutcome", "thresholdPp", "instruments", "polymarketTracking"}
                if current.model_dump(include=settings) != monitor.model_dump(include=settings):
                    db.execute("DELETE FROM prediction_window WHERE series = ?", (monitor.id,))
                    db.execute("DELETE FROM prediction_observation WHERE series = ?", (monitor.id,))
            db.execute("""
                INSERT INTO monitor_rule VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                enabled = excluded.enabled, next_run = excluded.next_run, revision = excluded.revision, data = excluded.data
            """, (monitor.id, monitor.enabled, _iso(next_at), monitor.revision,
                  monitor.model_dump_json(exclude=MONITOR_RECOVERY_FIELDS)))
            _save_monitor_recovery(db, monitor)
        return monitor

    def seed_monitor(self, monitor: Monitor) -> None:
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO monitor_rule VALUES (?, ?, ?, ?, ?)",
                       (monitor.id, monitor.enabled, _iso(monitor.nextRunAt), monitor.revision,
                        monitor.model_dump_json(exclude=MONITOR_RECOVERY_FIELDS)))

    def prediction_quotes(self, prediction: Prediction, expires: datetime) -> Generator[MarketMark]:
        with self.connect() as db:
            rows = db.execute("""
                SELECT mark.value, report.created FROM research_report AS report
                CROSS JOIN json_each(report.data, '$.marks') AS mark
                WHERE report.period = 'intraday' AND report.created > ? AND report.created < ?
                  AND json_extract(mark.value, '$.id') = ? AND json_extract(mark.value, '$.source') = ?
                  AND json_extract(mark.value, '$.quality') = 'delayed'
                ORDER BY report.created, report.rowid
            """, (_iso(prediction.createdAt), _iso(expires), f"{prediction.instrumentId}:intraday", prediction.source))
            for data, created in rows:
                mark = MarketMark.model_validate_json(data)
                if mark.asOf is not None and prediction.createdAt < mark.asOf <= datetime.fromisoformat(created):
                    yield mark


    def add_prediction(self, prediction: Prediction) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO prediction VALUES (?, ?, ?)", (prediction.id, _iso(prediction.createdAt), prediction.model_dump_json()))

    def predictions(self) -> tuple[list[Prediction], dict[str, PredictionEvaluation]]:
        with self.connect() as db:
            db.execute("BEGIN")
            predictions = _rows(db.execute("SELECT data FROM prediction ORDER BY created DESC"), Prediction)
            evaluations = _rows(db.execute("SELECT data FROM prediction_evaluation"), PredictionEvaluation)
            return predictions, {item.predictionId: item for item in evaluations}

    def prediction(self, prediction_id: str) -> tuple[Prediction, PredictionEvaluation | None] | None:
        with self.connect() as db:
            row = db.execute("""
                SELECT p.data, e.data FROM prediction p LEFT JOIN prediction_evaluation e ON p.id = e.id WHERE p.id = ?
            """, (prediction_id,)).fetchone()
        if row is None:
            return None
        evaluation = PredictionEvaluation.model_validate_json(row[1]) if row[1] is not None else None
        return Prediction.model_validate_json(row[0]), evaluation

    def pending(self) -> list[Prediction]:
        with self.connect() as db:
            return _rows(db.execute("""
                SELECT p.data FROM prediction p LEFT JOIN prediction_evaluation e ON p.id = e.id
                WHERE e.id IS NULL ORDER BY p.created
            """), Prediction)

    def positions(self) -> list[PortfolioPosition]:
        with self.connect() as db:
            return _rows(db.execute("SELECT data FROM portfolio_position ORDER BY instrument_id"), PortfolioPosition)

    def position_ledger(self) -> positions_db.PositionLedger:
        with self.connect() as db:
            return positions_db.ledger(db)

    def priced_ledger(
        self, db: sqlite3.Connection, benchmark: str | None = None,
    ) -> tuple[positions_db.PositionLedger, dict[str, Overview]]:
        # ledger starts the WAL read transaction. A concurrently archived report must
        # not replace the prices of only the last few positions in a single valuation.
        ledger = positions_db.ledger(db)
        instruments = dict.fromkeys(position.instrumentId for position in ledger.positions)
        if benchmark:
            instruments[benchmark] = None
        prices = {key: item for key in instruments if (item := self._snapshot(db, key))}
        return ledger, prices

    def position_operations(self, before: int | None) -> positions_db.OperationPage:
        with self.connect() as db:
            return positions_db.operations(db, before)

    def save_positions(
        self, positions: list[PortfolioPosition], currencies: dict[str, str], now: datetime, *,
        revision: int | None, importing: bool = False, create_only: bool = False,
    ) -> list[PortfolioPosition]:
        with self.connect() as db:
            return positions_db.save_positions(db, positions, currencies, now, revision=revision,
                                               importing=importing, create_only=create_only)

    def remove_position(self, instrument_id: str, currency: str | None, now: datetime, revision: int | None) -> bool:
        with self.connect() as db:
            return positions_db.remove_position(db, instrument_id, currency, now, revision)

    def record_trade(self, trade: positions_db.PositionTrade, currency: str, now: datetime) -> positions_db.PositionOperation:
        with self.connect() as db:
            return positions_db.record_trade(db, trade, currency, now)
