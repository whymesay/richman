"""Versioned private company notebook. All entries live in the personal research archive."""

import json
from datetime import date, datetime
from sqlite3 import Connection
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, Field, HttpUrl, StringConstraints, field_validator, model_validator

from .models import UtcDatetime
from .research_models import Input, Reading

COMPANY_SCHEMA = """
CREATE TABLE IF NOT EXISTS company_job (
    instrument TEXT PRIMARY KEY, checked TEXT, due TEXT NOT NULL, lease TEXT, state TEXT NOT NULL,
    issue TEXT, pinned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS company_study (
    instrument TEXT NOT NULL, id TEXT PRIMARY KEY, created TEXT NOT NULL, fingerprint TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS company_study_time ON company_study(instrument,created DESC);
CREATE TABLE IF NOT EXISTS company_agent_settings (
    id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL, daily_calls INTEGER NOT NULL, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS company_peer_check (
    instrument TEXT PRIMARY KEY, checked TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS company_forecast (
    instrument TEXT NOT NULL, source TEXT NOT NULL, period TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(instrument,source,period)
);
CREATE TABLE IF NOT EXISTS company_source (
    instrument TEXT NOT NULL, id TEXT NOT NULL, observed TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(instrument,id)
);
CREATE TABLE IF NOT EXISTS company_attempt (
    id TEXT PRIMARY KEY, instrument TEXT NOT NULL, day TEXT NOT NULL, fingerprint TEXT NOT NULL,
    UNIQUE(instrument,day,fingerprint)
);
CREATE TABLE IF NOT EXISTS company_record (
    demo INTEGER NOT NULL, instrument TEXT NOT NULL, revision INTEGER NOT NULL,
    id TEXT NOT NULL, kind TEXT NOT NULL, archived INTEGER NOT NULL, due TEXT, data TEXT NOT NULL,
    PRIMARY KEY (demo, instrument, revision)
);
CREATE INDEX IF NOT EXISTS company_versions ON company_record(demo, instrument, id, revision DESC);
CREATE TABLE IF NOT EXISTS company_filing (
    instrument TEXT NOT NULL, cik TEXT NOT NULL, filing TEXT NOT NULL, observed TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(instrument, cik, filing)
);
CREATE INDEX IF NOT EXISTS company_observations ON company_filing(instrument, observed);
CREATE INDEX IF NOT EXISTS company_periods ON company_filing(
    instrument, CASE WHEN json_valid(data) THEN json_extract(data, '$.end') END
);
CREATE TABLE IF NOT EXISTS company_sync (
    instrument TEXT PRIMARY KEY, cik TEXT NOT NULL, attempted TEXT NOT NULL, succeeded TEXT
);
CREATE TABLE IF NOT EXISTS company_price_history (
    instrument TEXT PRIMARY KEY, through TEXT NOT NULL, fetched TEXT NOT NULL,
    version TEXT NOT NULL, data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS company_equity_call (
    instrument TEXT NOT NULL, rule TEXT NOT NULL, session TEXT NOT NULL,
    recorded TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(instrument,rule,session)
);
"""

Short = Annotated[str, StringConstraints(min_length=1, max_length=160)]
Note = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Amount = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=-1e10, le=1e10)]
Period = Literal["quarter", "annual"]


class Sourced(Input):
    url: HttpUrl | None = None

    @field_validator("url")
    @classmethod
    def public_link(cls, url: HttpUrl | None) -> HttpUrl | None:
        if url and (url.username or url.password):
            raise ValueError("credential_url")
        return url


class CompanyProfile(Sourced):
    kind: Literal["profile"]
    industry: Short
    business: Note
    advantage: Note
    risk: Note


class Rationale(Sourced):
    kind: Literal["rationale"]
    title: Short
    indicator: Note
    invalidation: Note
    status: Literal["watch", "supported", "challenged", "invalidated"]
    note: Note
    due: date


class Commitment(Sourced):
    kind: Literal["commitment"]
    title: Short
    speaker: Short
    issued: date
    due: date
    target: Note
    status: Literal["pending", "met", "partial", "missed", "withdrawn"]
    result: Note | None
    resultUrl: HttpUrl | None

    @model_validator(mode="after")
    def check_result(self) -> Self:
        self.public_link(self.resultUrl)
        if self.due < self.issued or (self.status != "pending" and not self.result):
            raise ValueError("invalid_commitment")
        return self


class Milestone(Sourced):
    kind: Literal["event"]
    title: Short
    day: date
    category: Literal["product", "strategy", "regulation", "management", "earnings", "other"]
    impact: Note
    direction: Literal["positive", "negative", "uncertain"]


class ConnectionNote(Sourced):
    kind: Literal["link"]
    relation: Literal["peer", "supplier", "customer"]
    target: Short
    segment: Short
    mechanism: Note
    signal: Note


class Case(Input):
    growth: float = Field(strict=True, ge=-95, le=200)
    multiple: float = Field(strict=True, gt=0, le=500)


class Valuation(Sourced):
    kind: Literal["valuation"]
    title: Short
    asOf: date
    eps: float = Field(strict=True, gt=0, le=1e6)
    price: float = Field(strict=True, gt=0, le=1e7)
    years: int = Field(strict=True, ge=1, le=10)
    discount: float = Field(strict=True, ge=0, le=100)
    cases: list[Case] = Field(min_length=3, max_length=3)
    note: Note


class Figures(Input):
    # All amounts in USD millions except diluted EPS in USD/share.
    period: Period
    end: date
    filed: date
    revenue: Amount = Field(gt=0)
    gross: Amount | None = None
    operating: Amount | None = None
    net: Amount | None = None
    cash: Amount | None = None
    capex: Amount | None = Field(default=None, ge=0)
    eps: Amount | None = None
    assets: Amount | None = Field(default=None, ge=0)
    liabilities: Amount | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_dates(self) -> Self:
        if self.end > self.filed:
            raise ValueError("invalid_filing_date")
        return self


class Statement(Figures, Sourced):
    kind: Literal["statement"]
    reference: Short


class Review(Input):
    kind: Literal["review"]
    conclusion: Note
    challenge: Note
    nextCheck: Note
    due: date


class Citation(BaseModel):
    id: str
    title: str
    detail: str
    date: date
    source: str
    url: str | None


class Memo(Input):
    kind: Literal["memo"]
    question: Short
    method: Literal["rules", "local_model"]
    model: str | None
    reading: Reading


Draft = Annotated[CompanyProfile | Rationale | Commitment | Milestone | ConnectionNote | Valuation | Statement | Review,
                  Field(discriminator="kind")]


class RecordChange(Input):
    revision: int = Field(strict=True, ge=0)
    id: Short | None = None
    data: Draft
    context: str | None = None


class CompanyRecord(BaseModel):
    id: str
    revision: int
    at: UtcDatetime
    archived: bool
    data: Annotated[Draft | Memo, Field(discriminator="kind")]
    evidence: list[Citation]


class RecordConflict(Exception):
    pass


def latest(db: Connection, scope: tuple[bool, str]) -> list[CompanyRecord]:
    return [CompanyRecord.model_validate_json(row[0]) for row in db.execute("""
        SELECT data FROM company_record WHERE demo=? AND instrument=? AND revision IN (
            SELECT max(revision) FROM company_record WHERE demo=? AND instrument=? GROUP BY id
        ) ORDER BY revision DESC
    """, scope + scope)]


def first_versions(db: Connection, scope: tuple[bool, str], ids: list[str]) -> dict[str, CompanyRecord]:
    """Read the originals of just the active entries cited by this page."""
    if not ids:
        return {}
    rows = db.execute("""
        SELECT id, data FROM company_record WHERE demo=? AND instrument=? AND revision IN (
            SELECT min(revision) FROM company_record
            WHERE demo=? AND instrument=? AND id IN (SELECT value FROM json_each(?)) GROUP BY id
        )
    """, (*scope, *scope, json.dumps(ids)))
    return {key: CompanyRecord.model_validate_json(raw) for key, raw in rows}


def save(db: Connection, scope: tuple[bool, str], now: datetime, revision: int, *,
         data: Draft | Memo | None = None, record_id: str | None = None,
         evidence: list[Citation] | None = None) -> CompanyRecord:
    # Serialise only the short compare-and-append, never collection or inference.
    db.execute("BEGIN IMMEDIATE")
    records = latest(db, scope)
    if revision != (records[0].revision if records else 0):
        raise RecordConflict("company_changed")
    old = next((r for r in records if r.id == record_id), None)
    if record_id and not old:
        raise RecordConflict("company_record_missing")
    if data is None:
        if not old:
            raise RecordConflict("company_record_missing")
        record = old.model_copy(update={"revision": revision + 1, "at": now, "archived": not old.archived})
    else:
        if old and (old.data.kind != data.kind or old.archived or data.kind in ("memo", "review")):
            raise RecordConflict("company_record_locked")
        record = CompanyRecord(id=record_id or uuid4().hex, revision=revision + 1, at=now,
                               archived=False, data=data, evidence=evidence or [])
    row = record.data
    others = [r.data for r in records if not r.archived and r.id != record.id and r.data.kind == row.kind]
    if not record.archived and any(
        isinstance(row, CompanyProfile)
        or isinstance(row, Statement) and (row.period, row.end) == (item.period, item.end)
        or isinstance(row, ConnectionNote) and (row.relation, row.target) == (item.relation, item.target)
        for item in others
    ):
        raise RecordConflict("company_duplicate")
    due = None
    if (isinstance(row, Review) or isinstance(row, Commitment) and row.status == "pending"
            or isinstance(row, Rationale) and row.status != "invalidated"):
        due = row.due
    db.execute("INSERT INTO company_record VALUES (?,?,?,?,?,?,?,?)", (
        *scope, record.revision, record.id, row.kind, record.archived, due.isoformat() if due else None,
        record.model_dump_json(),
    ))
    return record


def schedule(db: Connection, demo: bool) -> dict[str, date]:
    """Each new review supersedes the previous review's reminder, never an open promise."""
    rows = db.execute("""
        WITH current AS (
            SELECT instrument, kind, revision, due, archived,
                   row_number() OVER (PARTITION BY instrument, id ORDER BY revision DESC) AS version
            FROM company_record WHERE demo=?
        ), active AS (
            SELECT *, row_number() OVER (PARTITION BY instrument, kind ORDER BY revision DESC) AS rank
            FROM current WHERE version=1 AND NOT archived AND due IS NOT NULL
        )
        SELECT instrument, min(due) FROM active WHERE kind != 'review' OR rank=1 GROUP BY instrument
    """, (demo,))
    return {instrument: date.fromisoformat(day) for instrument, day in rows}
