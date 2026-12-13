import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from math import ceil
from statistics import fmean
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from .models import SourceMeta, UtcDatetime
from .research_api import Engine
from .research_quality_capture import quality_sample


router = APIRouter(prefix="/api/v1/research", tags=["Research quality"])
Status = Literal["fresh", "stale", "empty", "unavailable"]
FailureReason = Literal["timeout", "io_error", "invalid_value", "upstream_unavailable", "configuration", "unknown"]


class QualityDetail(BaseModel):
    reportId: str
    createdAt: UtcDatetime
    scope: Literal["snapshot", "news", "feed", "prediction", "derivative", "archive"]
    target: str | None
    status: Status
    elapsedMs: float | None
    reason: FailureReason | None


class ProviderQuality(BaseModel):
    source: str
    mode: Literal["demo", "live", "unknown"]
    total: int
    fresh: int
    stale: int
    empty: int
    unavailable: int
    successRate: float
    timedCount: int
    meanMs: float | None
    p95Ms: float | None
    lastFailure: QualityDetail | None
    recent: list[QualityDetail]


class QualityReport(BaseModel):
    days: int
    startAt: UtcDatetime
    endAt: UtcDatetime
    reportCount: int
    legacyCount: int
    excludedCount: int
    providers: list[ProviderQuality]


@router.get("/quality")
def quality(engine: Engine, days: Annotated[int, Query(ge=1, le=90)] = 7) -> QualityReport:
    """Status of archived outputs, grouped by source. Timings measure collection calls, not network RTT."""
    end = engine.now().astimezone(UTC)
    start = end - timedelta(days=days)
    counts: dict[str, Counter] = defaultdict(Counter)
    times: dict[str, list[float]] = defaultdict(list)
    failures: dict[str, QualityDetail] = {}
    recent: dict[str, list[QualityDetail]] = defaultdict(list)
    reports = legacy = excluded = 0
    with engine.store.connect() as db:
        # Read only the source array on archives predating measured samples, never the full reports.
        measured = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'research_quality'").fetchone()
        projection = "q.data" if measured else "NULL"
        join = "LEFT JOIN research_quality q ON q.report_id = r.id" if measured else ""
        rows = db.execute(f"""
            SELECT r.id, r.created, {projection} IS NULL, COALESCE({projection}, json_extract(r.data, '$.sources'))
            FROM research_report r {join}
            WHERE r.created >= ? AND r.created <= ? ORDER BY r.created DESC, r.rowid DESC
        """, (start.isoformat(timespec="microseconds"), end.isoformat(timespec="microseconds")))
        for report_id, created, is_legacy, payload in rows:
            reports += 1
            legacy += is_legacy
            for item in json.loads(payload or "[]"):
                if is_legacy:
                    item = quality_sample(SourceMeta.model_validate(item), "archive")
                if item.get("excluded"):
                    excluded += 1
                    continue
                source, status = item["source"], item["status"]
                counts[source][status] += 1
                if item["elapsedMs"] is not None:
                    times[source].append(item["elapsedMs"])
                failed = status == "unavailable" or item["reason"] is not None
                if len(recent[source]) < 8 or (failed and source not in failures):
                    detail = QualityDetail(
                        reportId=report_id, createdAt=datetime.fromisoformat(created), status=status,
                        scope=item["scope"], target=item["target"], elapsedMs=item["elapsedMs"],
                        reason=item["reason"] or ("unknown" if failed else None),
                    )
                    if len(recent[source]) < 8:
                        recent[source].append(detail)
                    if failed:
                        failures.setdefault(source, detail)
    providers = []
    for name, counter in counts.items():
        measured_times = sorted(times[name])
        count = len(measured_times)
        providers.append(ProviderQuality(
            source=name, mode=name if name in ("demo", "unknown") else "live", total=counter.total(),
            fresh=counter["fresh"], stale=counter["stale"], empty=counter["empty"], unavailable=counter["unavailable"],
            successRate=counter["fresh"] / counter.total(), timedCount=count,
            meanMs=round(fmean(measured_times), 3) if count else None,
            p95Ms=measured_times[ceil(count * .95) - 1] if count else None,
            lastFailure=failures.get(name), recent=recent[name],
        ))
    providers.sort(key=lambda row: (row.mode != "live", row.mode == "demo", row.successRate, row.source))
    return QualityReport(days=days, startAt=start, endAt=end, reportCount=reports, legacyCount=legacy,
                         excludedCount=excluded, providers=providers)
