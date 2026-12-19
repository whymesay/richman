"""One public archive, one scheduler lease and two sublimits inside the shared ledgers."""
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .research_claude import ClaudeError
from .research_grid_replay import LOAD_SCHEMA
from .research_public import _QuotaReached, _usage_snapshot

RADAR_SCHEMA = LOAD_SCHEMA + """
CREATE TABLE IF NOT EXISTS radar_agent_run (
    id TEXT PRIMARY KEY, event TEXT NOT NULL, started TEXT NOT NULL, parent TEXT,
    mode TEXT NOT NULL, published TEXT, detected TEXT, checkpoint TEXT,
    UNIQUE(event, parent)
);
CREATE UNIQUE INDEX IF NOT EXISTS radar_agent_initial ON radar_agent_run(event) WHERE parent IS NULL;
CREATE INDEX IF NOT EXISTS radar_agent_started ON radar_agent_run(started);
CREATE TABLE IF NOT EXISTS radar_watch_range (
    report TEXT PRIMARY KEY, registered TEXT NOT NULL, observations TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_agent_basis (
    report TEXT PRIMARY KEY, original TEXT NOT NULL, as_of TEXT NOT NULL,
    UNIQUE(original,as_of)
);
CREATE TABLE IF NOT EXISTS radar_agent_delivery (
    report TEXT PRIMARY KEY, original TEXT NOT NULL, as_of TEXT NOT NULL, topic TEXT NOT NULL,
    UNIQUE(original,topic)
);
CREATE VIEW IF NOT EXISTS radar_agent_attempts AS
    SELECT report,original,as_of FROM radar_agent_basis
    UNION ALL SELECT report,original,as_of FROM radar_agent_delivery;
CREATE TABLE IF NOT EXISTS radar_agent_log (
    report TEXT NOT NULL, position INTEGER NOT NULL, stamp TEXT NOT NULL, tool TEXT NOT NULL, topic TEXT NOT NULL,
    outcome TEXT NOT NULL, amount INTEGER NOT NULL, PRIMARY KEY(report, position)
);
CREATE TABLE IF NOT EXISTS radar_web_policy (
    id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL CHECK(mode IN ('shared','priority','off'))
);
CREATE TABLE IF NOT EXISTS radar_agent_settings (
    id INTEGER PRIMARY KEY CHECK(id=1), review_hours INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_agent_supply (
    report TEXT PRIMARY KEY, topic TEXT NOT NULL, received TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_agent_cross (
    report TEXT NOT NULL, received TEXT NOT NULL, checkpoint TEXT NOT NULL,
    PRIMARY KEY(report,received)
);
CREATE TABLE IF NOT EXISTS radar_agent_change (
    report TEXT NOT NULL, detected TEXT NOT NULL, checkpoint TEXT NOT NULL,
    PRIMARY KEY(report, detected)
);
CREATE TABLE IF NOT EXISTS radar_scan (
    completed TEXT PRIMARY KEY, source TEXT, outcome TEXT, model TEXT, issue TEXT
);
CREATE TABLE IF NOT EXISTS radar_desktop (
    id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL, after_stamp TEXT NOT NULL,
    attempted TEXT, outcome TEXT
);
CREATE TABLE IF NOT EXISTS radar_gateway_state (
    id INTEGER PRIMARY KEY CHECK(id=1), reachable INTEGER NOT NULL, observed TEXT NOT NULL, since TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_reserve_funding (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_chip_rates (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_chip_basis (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL, complete INTEGER NOT NULL CHECK(complete IN (0,1))
);
CREATE TABLE IF NOT EXISTS radar_position_context (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_micron_timing (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_grid_early (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_grid_pairs (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_grid_inputs (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_uprates (
    url TEXT PRIMARY KEY, attempted TEXT NOT NULL, event TEXT NOT NULL, payload TEXT
);
CREATE TABLE IF NOT EXISTS radar_treasury_test (
    event TEXT PRIMARY KEY, report TEXT NOT NULL, registered TEXT NOT NULL,
    oldest INTEGER NOT NULL, middle INTEGER NOT NULL, latest INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_strength (
    event TEXT PRIMARY KEY, report TEXT NOT NULL, registered TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_flow_split (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_rotation_basis (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_power_baseline (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_position_review (
    event TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS radar_collection_check (
    event TEXT NOT NULL, symbol TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(event,symbol)
);
CREATE TABLE IF NOT EXISTS radar_balance (
    event TEXT NOT NULL, symbol TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(event,symbol)
);
CREATE TABLE IF NOT EXISTS radar_followup (
    event TEXT NOT NULL, kind TEXT NOT NULL, recorded TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(event,kind)
);
CREATE TABLE IF NOT EXISTS radar_control (
    id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT -1, requests INTEGER NOT NULL DEFAULT 16,
    grid_hours INTEGER NOT NULL DEFAULT 12,
    revision TEXT NOT NULL, token TEXT, lease_until TEXT, next_scan TEXT, completed TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS radar_debit (
    id TEXT PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, cache_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS radar_day ON radar_debit(day,kind);
CREATE TABLE IF NOT EXISTS radar_source (
    source TEXT PRIMARY KEY, checked TEXT, fetched TEXT, due TEXT NOT NULL, state TEXT NOT NULL,
    document TEXT, etag TEXT, modified TEXT, failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS radar_event (
    id TEXT PRIMARY KEY, family TEXT NOT NULL, observed TEXT NOT NULL, opened TEXT NOT NULL, payload TEXT NOT NULL,
    updated TEXT NOT NULL, valid_until TEXT NOT NULL, closed TEXT, reason TEXT, seen TEXT, model_state TEXT NOT NULL, call_id TEXT
);
CREATE INDEX IF NOT EXISTS radar_family ON radar_event(family,closed,opened);
CREATE INDEX IF NOT EXISTS radar_call ON radar_event(call_id) WHERE call_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS radar_opened ON radar_event(opened,id);
CREATE INDEX IF NOT EXISTS radar_time ON radar_event(updated);
"""


class RadarPolicy(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    paused: bool
    desktop: Literal["off", "private", "summary"] = "off"
    dailyCalls: int | None = Field(ge=0, le=1000)
    dailyRequests: int = Field(ge=0, le=24)
    gridHours: Literal[3, 4, 6, 8, 12] = 12
    webMode: Literal["shared", "priority", "off"] = "shared"
    reviewHours: Literal[0, 1, 4, 12, 24] = 0
    revision: str = Field(pattern="^[a-f0-9]{32}$")


class PolicyChanged(Exception):
    pass


def policy(db) -> RadarPolicy:
    row = db.execute("""SELECT paused,calls,requests,revision,grid_hours,
                        (SELECT mode FROM radar_desktop WHERE id=1),
                        (SELECT review_hours FROM radar_agent_settings WHERE id=1),
                        (SELECT mode FROM radar_web_policy WHERE id=1)
                        FROM radar_control WHERE id=1""").fetchone()
    if not row:
        return RadarPolicy(paused=False, dailyCalls=None, dailyRequests=16, revision="0" * 32)
    if row[0] not in (0, 1):
        raise ValueError("invalid_policy")
    # Older archives seeded one call even before the first explicit edit.
    unlimited = row[1] == -1 or (row[1] == 1 and row[3] == "0" * 32)
    return RadarPolicy(paused=bool(row[0]), dailyCalls=None if unlimited else row[1], dailyRequests=row[2], revision=row[3],
                       gridHours=12 if row[3] == "0" * 32 else row[4], desktop=row[5] or "off", reviewHours=row[6] or 0, webMode=row[7] or "shared")


def update_policy(store, change: RadarPolicy, now=None) -> RadarPolicy:
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        prior = policy(db)
        if prior.revision != change.revision:
            raise PolicyChanged()
        db.execute("""
            INSERT INTO radar_control(id,paused,calls,requests,revision,grid_hours) VALUES(1,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET paused=excluded.paused, calls=excluded.calls,
                requests=excluded.requests, grid_hours=excluded.grid_hours, revision=excluded.revision, next_scan=NULL
        """, (int(change.paused), -1 if change.dailyCalls is None else change.dailyCalls,
               change.dailyRequests, uuid4().hex, change.gridHours))
        if prior.webMode != change.webMode:
            db.execute("""INSERT INTO radar_web_policy(id,mode) VALUES(1,?)
                          ON CONFLICT(id) DO UPDATE SET mode=excluded.mode""", (change.webMode,))
        if prior.reviewHours != change.reviewHours:
            db.execute('''INSERT INTO radar_agent_settings(id,review_hours) VALUES(1,?)
                          ON CONFLICT(id) DO UPDATE SET review_hours=excluded.review_hours''', (change.reviewHours,))
        if prior.desktop != change.desktop:
            # Opting in never replays the old inbox. The stamp doubles as a
            # durable cursor so a restart cannot resend a claimed alert.
            stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
            db.execute("""INSERT INTO radar_desktop(id,mode,after_stamp) VALUES(1,?,?)
                          ON CONFLICT(id) DO UPDATE SET mode=excluded.mode,after_stamp=excluded.after_stamp,
                              attempted=NULL,outcome=NULL""", (change.desktop, stamp))
        if prior.gridHours != change.gridHours:
            row = db.execute("SELECT checked FROM radar_source WHERE source='grid' AND state IN ('ok','unchanged')").fetchone()
            if row and row[0]:
                due = datetime.fromisoformat(row[0]) + timedelta(hours=change.gridHours)
                db.execute("UPDATE radar_source SET due=? WHERE source='grid'", (due.isoformat(),))
        return policy(db)


def count(db, now: datetime, kind: str) -> int:
    return db.execute("SELECT count(*) FROM radar_debit WHERE day=? AND kind=?",
                      (now.astimezone(UTC).date().isoformat(), kind)).fetchone()[0]


def acquire(store, now: datetime) -> str | None:
    token = uuid4().hex
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if policy(db).paused:
            return None
        db.execute("INSERT OR IGNORE INTO radar_control(id,revision) VALUES(1,?)", ("0" * 32,))
        claimed = db.execute("""
            UPDATE radar_control SET token=?,lease_until=? WHERE id=1
            AND (lease_until IS NULL OR lease_until<=?) AND (next_scan IS NULL OR next_scan<=?)
        """, (token, (now + timedelta(minutes=5)).isoformat(), now.isoformat(), now.isoformat()))
        return token if claimed.rowcount else None


def release(store, now, token, error=None, *, started=None, source=None, model=None, reachable=None):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("""
            UPDATE radar_control SET token=NULL,lease_until=NULL,completed=?,next_scan=?,error=?
            WHERE id=1 AND token=?
        """, (now.isoformat(), (now + timedelta(minutes=1)).isoformat(), error, token))
        if changed.rowcount:
            if reachable is None:
                db.execute("DELETE FROM radar_gateway_state")
            else:
                db.execute("""INSERT INTO radar_gateway_state VALUES(1,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET reachable=excluded.reachable, observed=excluded.observed,
                    since=CASE WHEN reachable=excluded.reachable AND observed>=? THEN since ELSE excluded.since END""",
                           (int(reachable), now.isoformat(), now.isoformat(), (now-timedelta(minutes=5)).isoformat()))
            outcome = None
            if source:
                result = db.execute("SELECT state,checked FROM radar_source WHERE source=?", (source,)).fetchone()
                outcome = result[0] if result and result[1] == (started or now).isoformat() else "skipped"
            db.execute("INSERT OR REPLACE INTO radar_scan(completed,source,outcome,model,issue) VALUES(?,?,?,?,?)",
                       (now.isoformat(), source, outcome, model, error))
            db.execute("DELETE FROM radar_scan WHERE completed<=?", ((now - timedelta(days=1)).isoformat(),))


def active(db, now, token):
    return bool(db.execute("SELECT 1 FROM radar_control WHERE token=? AND lease_until>? AND paused=0",
                           (token, now.isoformat())).fetchone())


def data_left(db, now):
    # Keep two data requests available for interactive use at the default limit.
    usage = _usage_snapshot(db, "grid", now)
    reserve = 2 if usage.dailyLimit >= 12 else 0
    return max(0, min(usage.remaining - reserve, policy(db).dailyRequests - count(db, now, "data")))


def request_guard(token, now, source, clock):
    def reserve(db):
        check = clock().astimezone(UTC)
        if (check.date() != now.date() or not active(db, check, token)
                or not data_left(db, now)):
            raise _QuotaReached()
        db.execute("INSERT INTO radar_debit(id,day,kind,source) VALUES(?,?,'data',?)",
                   (uuid4().hex, now.date().isoformat(), source))
    return reserve


def family_wait(db, family, now, hours):
    if not hours:
        return False
    return bool(db.execute("""SELECT 1 FROM radar_event e JOIN radar_debit d ON d.source=e.id
                              JOIN claude_research_call c ON d.id=c.id
                              WHERE e.family=? AND d.kind='model' AND c.started>?""",
                           (family, (now - timedelta(hours=hours)).isoformat())).fetchone())


def model_guard(token, now, event_id, clock):
    def reserve(db, cache_key, call_id):
        check = clock().astimezone(UTC)
        if check.date() != now.date() or not active(db, check, token):
            raise ClaudeError("claude_packet_changed")
        settings = policy(db)
        cap = settings.dailyCalls
        if settings.reviewHours:
            row = db.execute("SELECT family FROM radar_event WHERE id=?", (event_id,)).fetchone()
            if row and family_wait(db, row[0], check, settings.reviewHours):
                raise ClaudeError("claude_packet_changed")
        if cap is not None and count(db, now, "model") >= cap:
            raise ClaudeError("radar_limit")
        # A failed or interrupted attempt is never automatically retried, even tomorrow.
        if db.execute("SELECT 1 FROM claude_research_call WHERE cache_key=?", (cache_key,)).fetchone():
            raise ClaudeError("radar_attempted")
        if db.execute("SELECT 1 FROM radar_debit WHERE kind='model' AND (source=? OR cache_key=?)",
                      (event_id, cache_key)).fetchone():
            raise ClaudeError("radar_attempted")
        claimed = db.execute("""
            UPDATE radar_event SET call_id=?,model_state='running'
            WHERE id=? AND closed IS NULL AND call_id IS NULL AND valid_until>?
        """, (call_id, event_id, check.isoformat()))
        if not claimed.rowcount:
            raise ClaudeError("radar_attempted")
        db.execute("INSERT INTO radar_debit(id,day,kind,source,cache_key) VALUES(?,?,'model',?,?)",
                   (call_id, now.date().isoformat(), event_id, cache_key))
    return reserve


def inbox_rows(db, now):
    # Older initial agent runs stamped the event again just after publishing.
    # Keep its acknowledgement token; recognize that published report without replay.
    return db.execute("""
        SELECT e.id,e.updated,coalesce(f.title,json_extract(e.payload,'$.title')),
            CASE WHEN f.title IS NOT NULL THEN 'followup'
                 WHEN a.detected=e.updated THEN 'agentChanged'
                 WHEN second.received=e.updated THEN 'agentCross'
                 WHEN supply.received=e.updated THEN 'agentSupplied'
                 WHEN a.published=e.updated THEN 'ready'
                 ELSE coalesce(e.reason,e.model_state) END,
            json_extract(e.payload,'$.level')='priority' AND coalesce(e.reason,'')!='interval' AND
                ((e.closed IS NULL AND e.valid_until>?) OR f.title IS NOT NULL OR
                 coalesce(a.detected=e.updated OR a.published=e.updated OR supply.received=e.updated,0)) AS important,
            json_extract(e.payload,'$.level')='watch' AND
                (json_extract(e.payload,'$.topic') IN ('gridAhead','gridDemand','grid','regional','funding','sofrTail','fedStatement','macroFirst','issuerRelease','policyNotice')
                 OR ((f.title IS NOT NULL OR a.published=e.updated OR a.detected=e.updated OR supply.received=e.updated
                      OR (e.closed IS NULL AND e.model_state='ready' AND a.published<=e.updated
                          AND a.started<=a.published AND a.event=e.id))
                     AND json_extract(e.payload,'$.topic') IN ('positions','flows','etf','realRates','MSFT','NVDA','MU'))) AND
                coalesce(e.reason,'') NOT IN ('interval','escalated','superseded') AND
                e.updated BETWEEN ? AND ? AND
                ((e.closed IS NULL AND e.valid_until>?) OR f.title IS NOT NULL OR e.reason='revised') AS early
        FROM radar_event e LEFT JOIN radar_agent_run a ON a.id=e.call_id AND a.event=e.id
        LEFT JOIN radar_agent_cross second ON second.report=a.id AND second.received=e.updated
        LEFT JOIN radar_agent_supply supply ON supply.report=a.id LEFT JOIN (
            SELECT event, recorded, coalesce(max(CASE WHEN kind='chipStrength2' THEN json_extract(payload,'$.title') END),
                                            min(json_extract(payload,'$.title'))) AS title
            FROM radar_followup WHERE json_valid(payload) GROUP BY event, recorded
        ) f ON f.event=e.id AND f.recorded=e.updated
        WHERE e.seen IS NULL AND e.reason IS NOT 'invalid'
          AND CASE WHEN json_valid(e.payload) THEN json_type(e.payload,'$.title')='text' ELSE 0 END
        ORDER BY (important OR coalesce(early,0)) DESC,e.updated DESC,important DESC,e.id DESC LIMIT 8
    """, (now.isoformat(), (now - timedelta(hours=24)).isoformat(), now.isoformat(), now.isoformat()))
