"""Per-archive ceilings. The server configuration always remains an upper bound."""

from sqlite3 import DatabaseError
from typing import Annotated
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class ArchiveLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dailyRequests: Annotated[int, Field(ge=0, le=1000)] | None
    monthlyRequests: Annotated[int, Field(ge=0, le=31000)] | None
    callMicros: Annotated[int, Field(ge=0, le=10_000_000)] | None = None
    dailyMicros: Annotated[int, Field(ge=0, le=10_000_000)] | None
    monthlyMicros: Annotated[int, Field(ge=0, le=310_000_000)] | None


class LimitChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern="^[a-f0-9]{32}$")
    limits: ArchiveLimits


class LimitView(LimitChange):
    server: ArchiveLimits
    effective: ArchiveLimits
    editable: bool


class InvalidLimits(Exception):
    pass


INITIAL = "0" * 32


def ceiling(server: int | None, saved: int | None):
    if saved is None:
        return server
    return saved if server is None else min(saved, server)


def read_limits(db) -> LimitChange:
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='public_budget_limits' AND type='table'").fetchone():
            rows = db.execute("SELECT id,settings FROM public_budget_limits LIMIT 2").fetchall()
            if rows:
                if (len(rows) != 1 or rows[0][0] != 1 or not isinstance(rows[0][1], str)
                        or len(rows[0][1]) > 1024):
                    raise InvalidLimits
                item = LimitChange.model_validate_json(rows[0][1])
                if item.revision == INITIAL:
                    raise InvalidLimits
                return item
    except (DatabaseError, ValueError):
        raise InvalidLimits from None
    return LimitChange(revision=INITIAL, limits=ArchiveLimits(
        dailyRequests=None, monthlyRequests=None, dailyMicros=None, monthlyMicros=None))


def set_limits(db, change: LimitChange) -> bool:
    """Requires the same BEGIN IMMEDIATE transaction as the version check."""
    current = read_limits(db)
    if current.revision != change.revision:
        return False
    if current.limits != change.limits:
        updated = LimitChange(revision=uuid4().hex, limits=change.limits)
        db.execute("""
            INSERT INTO public_budget_limits(id,settings) VALUES(1,?)
            ON CONFLICT(id) DO UPDATE SET settings=excluded.settings
        """, (updated.model_dump_json(),))
    return True


def describe(change: LimitChange, server: ArchiveLimits, editable: bool) -> LimitView:
    values = {key: ceiling(value, getattr(change.limits, key)) for key, value in server.model_dump().items()}
    return LimitView(**change.model_dump(), effective=ArchiveLimits(**values), server=server, editable=editable)
