import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from json import dumps
from pathlib import Path
from threading import Lock
from typing import TypeVar
from uuid import uuid4

from pydantic import BaseModel

from .models import Overview
from .research_analysis import EVENT_WINDOW, event_evidence_versions, macro_evidence, with_event_analysis
from .research_metrics import BacktestResult, PortfolioPosition, Prediction, PredictionEvaluation, backtest_direction
from .research_models import (
    EvidenceItem, FinancialEvent, MarketMark, Monitor, MonitorDraft, MonitorEdit, ReportSummary,
    ResearchPeriod, ResearchReport, RunRecord, StoredEventAnalysis, StoredFinancialEvent, Thesis, ThesisDraft, ThesisEdit,
)
from .research_sources import SourceBatch


SCHEMA = """
CREATE TABLE IF NOT EXISTS research_run (
    id TEXT PRIMARY KEY, task_id TEXT, started TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS active_research ON research_run(status, started);
CREATE TABLE IF NOT EXISTS research_report (
    id TEXT PRIMARY KEY REFERENCES research_run(id), period TEXT NOT NULL, created TEXT NOT NULL,
    data TEXT NOT NULL, sources TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS report_created ON research_report(created DESC);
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
    evidence_id TEXT REFERENCES research_evidence(id), PRIMARY KEY(series, period, observed)
);
CREATE INDEX IF NOT EXISTS macro_replay ON macro_vintage(series, observed DESC, period DESC) WHERE evidence_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS prediction_observation (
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
CREATE TABLE IF NOT EXISTS prediction (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prediction_evaluation (id TEXT PRIMARY KEY REFERENCES prediction(id), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS portfolio_position (instrument_id TEXT PRIMARY KEY, data TEXT NOT NULL);
"""
Model = TypeVar("Model", bound=BaseModel)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _row(row: sqlite3.Row | None, model: type[Model]) -> Model | None:
    return None if row is None else model.model_validate_json(row[0])


def _rows(cursor: sqlite3.Cursor, model: type[Model]) -> list[Model]:
    return [model.model_validate_json(row[0]) for row in cursor]


def _archive_evidence(db: sqlite3.Connection, items: list[EvidenceItem]) -> None:
    db.executemany("INSERT OR IGNORE INTO research_evidence VALUES (?, ?)",
                   ((item.id, item.model_dump_json()) for item in items))


def _archive_macro(db: sqlite3.Connection, batch: SourceBatch, at: datetime) -> None:
    observed = _iso(at)
    statuses = {status.source: status.status for status in batch.statuses}
    for series in batch.macro:
        if statuses.get(f"fred:{series.id}", "fresh") != "fresh":
            continue
        # 每个观察期内的 observed 唯一。SQLite 取 MAX 所在行的 value。
        known = {period: value for period, value, _ in db.execute("""
            SELECT period, value, MAX(observed) FROM macro_vintage WHERE series = ? GROUP BY period
        """, (series.id,))}
        for point in series.observations:
            period = point.date.isoformat()
            if known.get(period) == point.value:
                continue
            evidence_id = None
            if known:
                item = macro_evidence(series, point, at)
                evidence_id = item.id
                db.execute("INSERT OR IGNORE INTO research_evidence VALUES (?, ?)", (item.id, item.model_dump_json()))
            db.execute("INSERT OR IGNORE INTO macro_vintage VALUES (?, ?, ?, ?, ?)",
                       (series.id, period, observed, point.value, evidence_id))


class ResearchConflict(Exception):
    pass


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

    def close(self) -> None:
        with self.lock:
            if self.keeper is not None:
                self.keeper.close()
                self.keeper = None
                self.initialized = False

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.target, uri=self.path is None or self.read_only, timeout=10, check_same_thread=False)
        db.execute("PRAGMA foreign_keys = ON")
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
                db.executescript(SCHEMA)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                        reports = db.execute("""
                            SELECT sources, created FROM research_report WHERE json_array_length(sources, '$.macro') > 0
                            ORDER BY created, rowid
                        """)
                        for data, created in reports:
                            _archive_macro(db, SourceBatch.model_validate_json(data), datetime.fromisoformat(created))
                        db.execute("PRAGMA user_version = 1")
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

    def claim(self, period: ResearchPeriod, now: datetime, task: Monitor | None, next_at: datetime | None) -> RunRecord:
        run = RunRecord(id=uuid4().hex, period=period, taskId=task.id if task else None, startedAt=now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("SELECT data FROM research_run WHERE status = 'running'")
            for old in _rows(active, RunRecord):
                if old.startedAt > now - timedelta(minutes=20):
                    raise ResearchConflict("research_running")
                failed = old.model_copy(update={"status": "failed", "completedAt": now, "reason": "run_interrupted"})
                db.execute("UPDATE research_run SET status = ?, data = ? WHERE id = ?", (failed.status, failed.model_dump_json(), old.id))
            if task and next_at is not None:
                updated = task.model_copy(update={"lastRunAt": now, "nextRunAt": next_at})
                cursor = db.execute("""
                    UPDATE monitor_rule SET next_run = ?, data = ?
                    WHERE id = ? AND revision = ? AND next_run = ? AND enabled = 1
                """, (_iso(next_at), updated.model_dump_json(), task.id, task.revision, _iso(task.nextRunAt)))
                if cursor.rowcount != 1:
                    raise ResearchConflict("monitor_changed")
            db.execute("INSERT INTO research_run VALUES (?, ?, ?, ?, ?)",
                       (run.id, run.taskId, _iso(now), run.status, run.model_dump_json()))
        return run

    def finish(
        self, run: RunRecord, now: datetime, *, report: ResearchReport | None = None,
        snapshots: dict[str, Overview] | None = None, batch: SourceBatch | None = None,
        events: list[StoredFinancialEvent] | None = None, event_analyses: dict[str, StoredEventAnalysis] | None = None,
        evaluations: list[PredictionEvaluation] | None = None,
        status: str = "completed", reason: str | None = None,
    ) -> None:
        done = run.model_copy(update={"status": status, "completedAt": now, "reason": reason})
        with self.connect() as db:
            cursor = db.execute("UPDATE research_run SET status = ?, data = ? WHERE id = ? AND status = 'running'",
                                (done.status, done.model_dump_json(), done.id))
            if cursor.rowcount != 1:
                raise ResearchConflict("run_expired")
            if report is not None and batch is not None:
                db.execute("INSERT INTO research_report VALUES (?, ?, ?, ?, ?)",
                           (report.id, report.period, _iso(report.createdAt), report.model_dump_json(), batch.model_dump_json()))
                for instrument, snapshot in (snapshots or {}).items():
                    # 对外快照 ID 忽略获取时间，以便行情引用保持稳定。归档按完整观测区分版本。
                    serialized = snapshot.model_dump_json()
                    archive_id = sha256(serialized.encode()).hexdigest()
                    db.execute("INSERT OR IGNORE INTO market_snapshot VALUES (?, ?)", (archive_id, serialized))
                    db.execute("INSERT INTO report_snapshot VALUES (?, ?, ?, ?)", (report.id, instrument, archive_id, _iso(now)))
                _archive_evidence(db, report.evidence)
                _archive_macro(db, batch, report.createdAt)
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

    def latest(self, period: ResearchPeriod | None = None, task_id: str | None = None) -> ResearchReport | None:
        with self.connect() as db:
            if task_id is not None:
                return _row(db.execute("""
                    SELECT r.data FROM research_report r JOIN research_run u ON u.id = r.id
                    WHERE u.task_id = ? ORDER BY r.created DESC LIMIT 1
                """, (task_id,)).fetchone(), ResearchReport)
            return _row(db.execute("""
                SELECT data FROM research_report WHERE (? IS NULL OR period = ?) ORDER BY created DESC LIMIT 1
            """, (period, period)).fetchone(), ResearchReport)

    def observe_probability(self, series: str, mark: MarketMark, evidence: EvidenceItem) -> MarketMark | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = _row(db.execute("SELECT data FROM prediction_observation WHERE series = ? AND mark_id = ?",
                                       (series, mark.id)).fetchone(), MarketMark)
            if mark.quality == "midpoint" and (previous is None or (mark.asOf and previous.asOf and mark.asOf > previous.asOf)):
                db.execute("INSERT OR REPLACE INTO prediction_observation VALUES (?, ?, ?)",
                           (series, mark.id, mark.model_dump_json()))
                db.execute("INSERT OR IGNORE INTO research_evidence VALUES (?, ?)", (evidence.id, evidence.model_dump_json()))
            return previous

    def macro_updates(self, series: str) -> list[tuple[str, str, datetime]]:
        with self.connect() as db:
            rows = db.execute("""
                SELECT json_extract(e.data, '$.title'), v.period, v.value, json_extract(e.data, '$.unit'), v.evidence_id, v.observed
                FROM macro_vintage v JOIN research_evidence e ON e.id = v.evidence_id
                WHERE v.series = ? AND v.evidence_id IS NOT NULL ORDER BY v.observed DESC, v.period DESC LIMIT 400
            """, (series,))
            return [(f"{title} · {period} · {value:g} {unit}", evidence_id, datetime.fromisoformat(observed))
                    for title, period, value, unit, evidence_id, observed in rows]

    def history(self, limit: int) -> list[ReportSummary]:
        with self.connect() as db:
            query = list(db.execute("""
                SELECT id, period, created, json_extract(data, '$.reading.headline'),
                       json_extract(data, '$.method'), json_extract(data, '$.taskId')
                FROM research_report ORDER BY created DESC LIMIT ?
            """, (limit,)))
        return [ReportSummary(id=row[0], period=row[1], createdAt=row[2], headline=row[3], method=row[4], taskId=row[5]) for row in query]

    def runs(self, limit: int = 30) -> list[RunRecord]:
        with self.connect() as db:
            return _rows(db.execute("SELECT data FROM research_run ORDER BY started DESC LIMIT ?", (limit,)), RunRecord)

    def source_batch(self, report_id: str | None = None) -> SourceBatch:
        with self.connect() as db:
            if report_id is None:
                row = db.execute("SELECT sources FROM research_report ORDER BY created DESC LIMIT 1").fetchone()
            else:
                row = db.execute("SELECT sources FROM research_report WHERE id = ?", (report_id,)).fetchone()
            return _row(row, SourceBatch) or SourceBatch()

    def snapshots(self, report_id: str) -> dict[str, Overview]:
        with self.connect() as db:
            query = db.execute("""
                SELECT s.data FROM report_snapshot r JOIN market_snapshot s ON r.snapshot_id = s.id WHERE r.report_id = ?
            """, (report_id,))
            return {snapshot.instrument.id: snapshot for snapshot in _rows(query, Overview)}

    def snapshot(self, instrument_id: str) -> Overview | None:
        with self.connect() as db:
            return _row(db.execute("""
                SELECT s.data FROM report_snapshot r JOIN market_snapshot s ON r.snapshot_id = s.id
                WHERE instrument_id = ? ORDER BY observed DESC LIMIT 1
            """, (instrument_id,)).fetchone(), Overview)

    def price_replay(self, snapshot: Overview, horizon: int, lookback: int) -> BacktestResult:
        with self.connect() as db:
            rows = db.execute("""
                SELECT MIN(r.observed), s.data FROM report_snapshot r JOIN market_snapshot s ON r.snapshot_id = s.id
                WHERE r.instrument_id = ? AND json_extract(s.data, '$.marketMeta.source') = ?
                GROUP BY r.snapshot_id ORDER BY MIN(r.observed), r.snapshot_id
            """, (snapshot.instrument.id, snapshot.marketMeta.source))
            archives = ((datetime.fromisoformat(observed), Overview.model_validate_json(data)) for observed, data in rows)
            return backtest_direction(snapshot, horizon, lookback, archives=archives)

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

    def event_candidates(self, news: list[EvidenceItem], archived: list[EvidenceItem]) -> list[StoredFinancialEvent]:
        published = [item.publishedAt for item in news if item.publishedAt is not None]
        if not published:
            return []
        start, end = _iso(min(published) - EVENT_WINDOW), _iso(max(published) + EVENT_WINDOW)
        with self.connect() as db:
            candidates = _rows(db.execute("""
                SELECT data FROM financial_event WHERE published BETWEEN ? AND ? ORDER BY published DESC, id
            """, (start, end)), StoredFinancialEvent)
            if archived:
                nearby_ids = {item.id for event in candidates for item in event.evidence}
                missing_ids = [item.id for item in archived if item.id not in nearby_ids]
                if missing_ids:
                    candidates.extend(_rows(db.execute("""
                        SELECT event.data FROM financial_event AS event
                        WHERE (event.published < ? OR event.published > ?) AND EXISTS (
                            SELECT 1 FROM json_each(event.data, '$.evidence') AS member
                            WHERE json_extract(member.value, '$.id') IN (SELECT value FROM json_each(?))
                        ) ORDER BY event.published DESC, event.id
                    """, (start, end, dumps(missing_ids))), StoredFinancialEvent))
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

    def events(self, limit: int = 100) -> list[FinancialEvent]:
        with self.connect() as db:
            db.execute("BEGIN")
            events = _rows(db.execute("SELECT data FROM financial_event ORDER BY published DESC, id LIMIT ?", (limit,)), FinancialEvent)
            analyses = self._event_analyses(db, [event.id for event in events]) if events else {}
        return [with_event_analysis(event, analysis, event_evidence_versions(event.evidence))
                if (analysis := analyses.get(event.id)) else event for event in events]

    def theses(self) -> list[Thesis]:
        with self.connect() as db:
            return _rows(db.execute("SELECT data FROM research_thesis ORDER BY rowid DESC"), Thesis)

    def thesis(self, thesis_id: str) -> Thesis | None:
        with self.connect() as db:
            return _row(db.execute("SELECT data FROM research_thesis WHERE id = ?", (thesis_id,)).fetchone(), Thesis)

    def revisions(self, thesis_id: str) -> list[Thesis]:
        with self.connect() as db:
            return _rows(db.execute("SELECT data FROM thesis_revision WHERE thesis_id = ? ORDER BY revision DESC", (thesis_id,)), Thesis)

    def save_thesis(self, draft: ThesisDraft | ThesisEdit, now: datetime, thesis_id: str | None = None) -> Thesis:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = _row(db.execute("SELECT data FROM research_thesis WHERE id = ?", (thesis_id,)).fetchone(), Thesis)
            if thesis_id is not None and current is None:
                raise KeyError(thesis_id)
            if isinstance(draft, ThesisEdit) and (current is None or draft.revision != current.revision):
                raise ResearchConflict("thesis_changed")
            thesis = Thesis(**draft.model_dump(exclude={"revision"}), id=thesis_id or uuid4().hex,
                            revision=current.revision + 1 if current else 1,
                            createdAt=current.createdAt if current else now, updatedAt=now)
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
                return _rows(db.execute("""
                    SELECT data FROM monitor_rule WHERE enabled = 1 AND next_run <= ? ORDER BY next_run LIMIT 4
                """, (_iso(due),)), Monitor)
            return _rows(db.execute("SELECT data FROM monitor_rule ORDER BY rowid"), Monitor)

    def monitor(self, monitor_id: str) -> Monitor | None:
        with self.connect() as db:
            return _row(db.execute("SELECT data FROM monitor_rule WHERE id = ?", (monitor_id,)).fetchone(), Monitor)

    def save_monitor(self, draft: MonitorDraft | MonitorEdit, next_at: datetime, monitor_id: str | None = None) -> Monitor:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = _row(db.execute("SELECT data FROM monitor_rule WHERE id = ?", (monitor_id,)).fetchone(), Monitor)
            if monitor_id is not None and current is None:
                raise KeyError(monitor_id)
            if isinstance(draft, MonitorEdit) and (current is None or draft.revision != current.revision):
                raise ResearchConflict("monitor_changed")
            monitor = Monitor(**draft.model_dump(exclude={"revision"}), id=monitor_id or uuid4().hex,
                              revision=current.revision + 1 if current else 1, nextRunAt=next_at,
                              lastRunAt=current.lastRunAt if current else None)
            db.execute("""
                INSERT INTO monitor_rule VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                enabled = excluded.enabled, next_run = excluded.next_run, revision = excluded.revision, data = excluded.data
            """, (monitor.id, monitor.enabled, _iso(next_at), monitor.revision, monitor.model_dump_json()))
        return monitor

    def seed_monitor(self, monitor: Monitor) -> None:
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO monitor_rule VALUES (?, ?, ?, ?, ?)",
                       (monitor.id, monitor.enabled, _iso(monitor.nextRunAt), monitor.revision, monitor.model_dump_json()))

    def add_prediction(self, prediction: Prediction) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO prediction VALUES (?, ?, ?)", (prediction.id, _iso(prediction.createdAt), prediction.model_dump_json()))

    def predictions(self) -> tuple[list[Prediction], dict[str, PredictionEvaluation]]:
        with self.connect() as db:
            db.execute("BEGIN")
            predictions = _rows(db.execute("SELECT data FROM prediction ORDER BY created DESC"), Prediction)
            evaluations = _rows(db.execute("SELECT data FROM prediction_evaluation"), PredictionEvaluation)
            return predictions, {item.predictionId: item for item in evaluations}

    def pending(self) -> list[Prediction]:
        with self.connect() as db:
            return _rows(db.execute("""
                SELECT p.data FROM prediction p LEFT JOIN prediction_evaluation e ON p.id = e.id
                WHERE e.id IS NULL ORDER BY p.created
            """), Prediction)

    def positions(self) -> list[PortfolioPosition]:
        with self.connect() as db:
            return _rows(db.execute("SELECT data FROM portfolio_position ORDER BY instrument_id"), PortfolioPosition)

    def save_positions(self, positions: list[PortfolioPosition]) -> None:
        with self.connect() as db:
            db.executemany("""
                INSERT INTO portfolio_position VALUES (?, ?) ON CONFLICT(instrument_id) DO UPDATE SET data = excluded.data
            """, [(position.instrumentId, position.model_dump_json()) for position in positions])

    def remove_position(self, instrument_id: str) -> bool:
        with self.connect() as db:
            return db.execute("DELETE FROM portfolio_position WHERE instrument_id = ?", (instrument_id,)).rowcount == 1
