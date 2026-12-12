"""Additive CPI archive. All functions operate inside a ResearchStore transaction."""
import sqlite3
import zlib
from datetime import UTC, datetime

from .research_macro_events import Release, Value

SCHEMA = """
CREATE TABLE IF NOT EXISTS macro_release (
    id TEXT PRIMARY KEY, reference_month TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
    scheduled_at TEXT, released_at TEXT, time_precision TEXT NOT NULL, release_number TEXT,
    official_url TEXT NOT NULL, first_seen_at TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS release_time ON macro_release(released_at);
CREATE TABLE IF NOT EXISTS macro_release_document (
    content_hash TEXT PRIMARY KEY, html_zlib BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS macro_release_version (
    id INTEGER PRIMARY KEY, release_id TEXT NOT NULL REFERENCES macro_release(id),
    known_at TEXT, fetched_at TEXT NOT NULL, source_url TEXT NOT NULL, content_hash TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS release_versions ON macro_release_version(release_id, fetched_at);
CREATE TABLE IF NOT EXISTS macro_release_value (
    id TEXT PRIMARY KEY, release_id TEXT NOT NULL REFERENCES macro_release(id), metric TEXT NOT NULL,
    value_pp TEXT, unit TEXT NOT NULL DEFAULT 'percent', period_months INTEGER NOT NULL, seasonality TEXT NOT NULL,
    value_kind TEXT NOT NULL, vintage_date TEXT, known_at TEXT, fetched_at TEXT NOT NULL, source TEXT NOT NULL,
    source_url TEXT NOT NULL, content_hash TEXT NOT NULL, missing_reason TEXT, data TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS first_print ON macro_release_value(release_id, metric) WHERE value_kind='initial';
CREATE INDEX IF NOT EXISTS value_versions ON macro_release_value(release_id, metric, known_at);
CREATE TABLE IF NOT EXISTS macro_value_conflict (
    id TEXT PRIMARY KEY, initial_id TEXT NOT NULL REFERENCES macro_release_value(id), data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS macro_expectation_snapshot (
    id TEXT PRIMARY KEY, release_id TEXT NOT NULL REFERENCES macro_release(id), metric TEXT NOT NULL,
    kind TEXT NOT NULL, provider TEXT NOT NULL, value_pp TEXT, unit TEXT NOT NULL DEFAULT 'percent',
    period_months INTEGER NOT NULL, seasonality TEXT NOT NULL, published_at TEXT, captured_at TEXT NOT NULL,
    known_at TEXT, time_precision TEXT NOT NULL, quality TEXT NOT NULL, source_url TEXT NOT NULL,
    raw_hash TEXT NOT NULL, source_record_id TEXT, evidence_note TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS expectation_pit
    ON macro_expectation_snapshot(release_id, metric, provider, kind, known_at DESC);
CREATE TABLE IF NOT EXISTS macro_sync_state (source TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cpi_lease (id TEXT PRIMARY KEY, owner TEXT, expires TEXT);
CREATE TABLE IF NOT EXISTS cpi_quote_batch (symbol TEXT PRIMARY KEY, fetched_at TEXT, data TEXT);
"""


def timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("naive_timestamp")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def basis(metric: str) -> tuple[int, str]:
    return (1, "SA") if metric.endswith("_mom") else (12, "NSA")


def _append_value(db: sqlite3.Connection, item: Value) -> None:
    target = f"US:CPI:{item.reference_month}"
    if item.value_kind == "initial":
        # A date-only document remains in the release version. It cannot reserve
        # the unique verified first print ahead of a fully timestamped copy.
        if item.known_at is None:
            return
        original = db.execute("""
            SELECT id, data FROM macro_release_value WHERE release_id=? AND metric=? AND value_kind='initial'
        """, (target, item.metric)).fetchone()
        if original:
            if Value.model_validate_json(original[1]).value_pp != item.value_pp:
                db.execute("INSERT OR IGNORE INTO macro_value_conflict VALUES (?,?,?)",
                           (item.id, original[0], item.model_dump_json()))
            return
    db.execute("""
        INSERT OR IGNORE INTO macro_release_value
            (id,release_id,metric,value_pp,period_months,seasonality,value_kind,vintage_date,known_at,fetched_at,
             source,source_url,content_hash,missing_reason,data)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (item.id, target, item.metric, str(item.value_pp) if item.value_pp is not None else None,
          *basis(item.metric), item.value_kind, str(item.vintage_date) if item.vintage_date else None,
          timestamp(item.known_at), timestamp(item.fetched_at), item.source, item.source_url, item.content_hash,
          item.missing_reason, item.model_dump_json()))


def save_release(db: sqlite3.Connection, release: Release, fetched: datetime) -> None:
    received = timestamp(fetched)
    document = zlib.compress(release.document) if release.document else None
    db.execute("BEGIN IMMEDIATE")
    if document:
        db.execute("INSERT OR IGNORE INTO macro_release_document VALUES (?,?)", (release.content_hash, document))
    previous = db.execute("SELECT data FROM macro_release WHERE id=?", (release.id,)).fetchone()
    old = Release.model_validate_json(previous[0]) if previous else None
    event = release.model_copy(update={"fetched_at": fetched, "values": []})
    # Keep a confirmed release when a stale calendar replays an older plan.
    # Newly fetched versions of the same announcement cannot move its original receipt.
    if not old or (old.status != "released" and (old.status != "not_published" or event.status == "released")) or (
        old.status == "released" and event.status == "released" and old.time_precision != "instant"
        and event.time_precision == "instant"
    ):
        db.execute("""
            INSERT INTO macro_release VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET status=excluded.status, scheduled_at=excluded.scheduled_at,
                released_at=excluded.released_at, time_precision=excluded.time_precision,
                release_number=excluded.release_number, official_url=excluded.official_url, data=excluded.data
        """, (event.id, event.reference_month, event.status, timestamp(event.scheduled_at),
              timestamp(event.released_at), event.time_precision, event.release_number,
              event.source_url, received, event.model_dump_json()))
    last = db.execute("""
        SELECT content_hash FROM macro_release_version WHERE release_id=? AND source_url=? ORDER BY id DESC LIMIT 1
    """, (event.id, event.source_url)).fetchone()
    changed_plan = old and old.status in ("scheduled", "cancelled") and (
        old.status, old.scheduled_at, old.event_date
    ) != (event.status, event.scheduled_at, event.event_date)
    if not last or last[0] != event.content_hash or changed_plan:
        # Retain the source rows as well, including older months in Table A
        # whose original release may not yet have arrived during the backfill.
        version = event.model_copy(update={"values": [v for v in release.values if v.value_kind != "vintage_derived"]})
        db.execute("""
            INSERT INTO macro_release_version(release_id,known_at,fetched_at,source_url,content_hash,data)
            VALUES (?,?,?,?,?,?)
        """, (event.id, timestamp(event.known_at), received, event.source_url,
              event.content_hash, version.model_dump_json()))
    if event.status != "released":
        return
    for value in release.values:
        month = value.reference_month or event.reference_month
        if month != event.reference_month and (
            value.value_kind != "revised" or month > event.reference_month or not db.execute(
                "SELECT 1 FROM macro_release WHERE reference_month=? AND status='released'", (month,)
            ).fetchone()
        ):
            continue
        _append_value(db, value.model_copy(update={"reference_month": month, "fetched_at": fetched}))
    if not old or old.status != "released":
        # Late arrival of a missing month. Replay *only* the previously captured
        # revisions referencing this month, retaining their own receipt times.
        for data, at in db.execute("""
            SELECT j.value, v.fetched_at FROM macro_release_version v, json_each(v.data, '$.values') j
            WHERE v.release_id > ? AND json_extract(j.value,'$.reference_month')=?
              AND json_extract(j.value,'$.value_kind')='revised'
        """, (event.id, event.reference_month)):
            _append_value(db, Value.model_validate_json(data).model_copy(update={"fetched_at": datetime.fromisoformat(at)}))


def releases(db: sqlite3.Connection, cutoff: datetime | None = None, *, operated: bool = False) -> list[Release]:
    db.execute("BEGIN")
    if cutoff is None:
        rows = db.execute("SELECT data FROM macro_release ORDER BY reference_month")
    else:
        # Unknown public availability only proves visibility at local receipt.
        # Select the actual version, never the mutable latest schedule, for this replay.
        rows = db.execute("""
            WITH versions AS (
                SELECT data, release_id, row_number() OVER (
                    PARTITION BY release_id ORDER BY
                    CASE json_extract(data,'$.status') WHEN 'released' THEN 2 WHEN 'not_published' THEN 1 ELSE 0 END DESC,
                    CASE WHEN json_extract(data,'$.status')='released'
                        THEN json_extract(data,'$.time_precision')='instant' ELSE 0 END DESC,
                    CASE WHEN json_extract(data,'$.status')='released' THEN id ELSE -id END
                ) AS rank FROM macro_release_version
                WHERE coalesce(known_at, fetched_at) <= ? AND (?=0 OR fetched_at <= ?)
            ) SELECT data FROM versions WHERE rank=1 ORDER BY release_id
        """, (timestamp(cutoff), int(operated), timestamp(cutoff)))
    events = {}
    for data, in rows:
        event = Release.model_validate_json(data)
        event.values = []
        events[event.id] = event
    for release_id, data in db.execute("SELECT release_id,data FROM macro_release_value ORDER BY coalesce(known_at,fetched_at),rowid"):
        event = events.get(release_id)
        if not event or event.status != "released":
            continue
        value = Value.model_validate_json(data)
        if cutoff and ((value.known_at or value.fetched_at) > cutoff or (operated and value.fetched_at > cutoff)):
            continue
        event.values.append(value)
    return list(events.values())
