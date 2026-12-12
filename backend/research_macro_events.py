"""CPI facts and the visibility rules shared by the importer and the replay."""
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from .models import SourceMeta, UtcDatetime

Metric = Literal["headline_mom", "headline_yoy", "core_mom", "core_yoy"]
METRICS = get_args(Metric)
Month = Annotated[str, Field(pattern=r"^(19[0-9]{2}|20[0-9]{2}|21[0-9]{2})-(0[1-9]|1[0-2])$")]
Provider = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]
Precision = Literal["instant", "date", "unknown"]
Mode = Literal["strict_archive", "as_operated", "exploratory"]
Kind = Literal["consensus", "nowcast"]


def month_offset(month: str, delta: int) -> str:
    year, index = divmod(int(month[:4]) * 12 + int(month[5:]) - 1 + delta, 12)
    return f"{year:04d}-{index + 1:02d}"


class CpiSourceStatus(SourceMeta):
    missingSessions: int | None = None
    lastAttemptAt: UtcDatetime | None = None
    nextAttemptAt: UtcDatetime | None = None
    errorCode: str | None = None
    coverageStart: str | None = None
    coverageEnd: str | None = None
    pendingDue: int = 0


class Value(BaseModel):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    metric: Metric
    value_pp: Decimal | None
    source_url: str
    content_hash: str
    value_kind: Literal["initial", "revised", "vintage_derived"] = "initial"
    known_at: UtcDatetime | None = None
    vintage_date: date | None = None
    missing_reason: str | None = None
    source: str = "bls:cpi"
    reference_month: Month | None = None
    evidence: str = ""
    fetched_at: UtcDatetime | None = None

    @property
    def id(self) -> str:
        return sha256(self.model_dump_json(exclude={"fetched_at"}).encode()).hexdigest()


class Release(BaseModel):
    reference_month: Month
    status: Literal["released", "scheduled", "cancelled", "not_published"]
    source_url: str
    content_hash: str
    scheduled_at: UtcDatetime | None = None
    released_at: UtcDatetime | None = None
    event_date: date | None = None
    time_precision: Precision = "unknown"
    release_number: str | None = None
    known_at: UtcDatetime | None = None
    evidence: str = ""
    values: list[Value] = Field(default_factory=list)
    document: bytes | None = Field(default=None, exclude=True, repr=False)
    fetched_at: UtcDatetime | None = None

    @property
    def id(self) -> str:
        return f"US:CPI:{self.reference_month}"


class Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False, extra="forbid")

    release_id: str
    metric: Metric
    kind: Kind = "consensus"
    provider: Provider
    value_pp: Decimal | None
    published_at: UtcDatetime | None = None
    captured_at: UtcDatetime
    known_at: UtcDatetime | None = None
    time_precision: Precision = "unknown"
    quality: Literal["live_pre_release", "verified_archive", "historical_unverified"]
    source_url: str
    raw_hash: str
    source_record_id: str | None = None
    evidence_note: str = ""
    raw_record: str = Field(default="", max_length=16384)

    @property
    def id(self) -> str:
        # File hash, batch membership and a repeated receipt do not change the source record.
        parts = (self.release_id, self.metric, self.kind, self.provider, self.quality, self.raw_hash)
        return sha256("\0".join(parts).encode()).hexdigest()


def select_snapshot(
    snapshots: list[Snapshot], *, released_at: datetime, metric: Metric, provider: str, kind: Kind, mode: Mode,
) -> tuple[Snapshot | None, str | None]:
    candidates = []
    reason = "missing_expectation"
    for item in snapshots:
        if (item.metric, item.provider, item.kind) != (metric, provider, kind) or item.value_pp is None:
            continue
        if item.published_at and item.published_at >= released_at:
            reason = "late_expectation"
            continue
        if item.quality == "historical_unverified":
            if mode != "exploratory":
                reason = "unverified_expectation"
                continue
            visible = item.known_at or datetime.min.replace(tzinfo=UTC)
        else:
            if not item.known_at or item.time_precision == "unknown":
                reason = "unverified_expectation"
                continue
            visible = max(item.known_at, item.published_at or item.known_at)
        # Receipt time gates local availability. It cannot resolve ties in a published version.
        require_receipt = item.quality == "live_pre_release" or mode == "as_operated"
        if visible >= released_at or (require_receipt and item.captured_at >= released_at):
            reason = "late_expectation"
            continue
        candidates.append((visible, item))
    if not candidates:
        return None, reason
    latest = max(at for at, _ in candidates)
    tied = [item for at, item in candidates if at == latest]
    if len({item.value_pp for item in tied}) != 1:
        return None, "conflicting_expectations"
    return min(tied, key=lambda item: (item.captured_at, item.id)), None
