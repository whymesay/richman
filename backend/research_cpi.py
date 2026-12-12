"""CPI event study. Pre-release evidence and adjusted outcome labels are separate."""
import re
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from math import sqrt
from statistics import fmean, median
from typing import TYPE_CHECKING, Literal

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, FiniteFloat, HttpUrl, StrictBool, field_validator

from .market import NEW_YORK
from .models import UtcDatetime
from .research_cpi_prices import CpiHorizon, PriceResult, study_prices
from .research_macro_events import (
    CpiSourceStatus, Kind, Metric, Mode, Month, Provider, Release, Snapshot, Value, month_offset, select_snapshot,
)

if TYPE_CHECKING:
    from .research_macro_sync import CpiSync
    from .research_store import ResearchStore


Surprise = Literal["hot", "inline", "cool"]


class CpiRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    startMonth: Month = "2023-11"
    endMonth: Month | None = None
    rolling36: StrictBool = False

    def bounds(self, cutoff: datetime) -> tuple[str, str]:
        end = self.endMonth or cutoff.astimezone(NEW_YORK).strftime("%Y-%m")
        start = month_offset(end, -35) if self.rolling36 else self.startMonth
        if start > end or start < "1900-01" or month_offset(start, 119) < end:
            raise ValueError("invalid_cpi_study")
        return start, end


class CpiStudyRequest(CpiRange):
    asOf: UtcDatetime | None = None
    metric: Metric = "headline_mom"
    expectationKind: Kind = "consensus"
    provider: Provider = "manual_verified"
    mode: Mode = "strict_archive"

    @field_validator("asOf", mode="before")
    @classmethod
    def require_timestamp(cls, value):
        if value is not None and not (isinstance(value, datetime) or isinstance(value, str) and "T" in value):
            raise ValueError("invalid_cpi_study")
        return value


class CpiSyncResult(BaseModel):
    status: Literal["synced", "busy", "throttled", "offline"]
    sources: list[CpiSourceStatus]


class CpiExcludedRelease(BaseModel):
    referenceMonth: str
    reason: str
    url: HttpUrl


class CpiPlan(BaseModel):
    referenceMonth: str
    scheduledAt: UtcDatetime | None
    url: HttpUrl


class CpiEvidence(BaseModel):
    id: str
    source: str
    sourceUrl: HttpUrl
    quality: str
    knownAt: UtcDatetime | None
    capturedAt: UtcDatetime
    publishedAt: UtcDatetime | None
    vintageDate: date | None
    rawHash: str
    timePrecision: str
    valuePp: FiniteFloat | None
    evidenceNote: str
    missingReason: str | None


class CalendarNote(BaseModel):
    title: str
    source: str
    url: HttpUrl
    reportId: str
    archivedAt: UtcDatetime
    scheduledAt: UtcDatetime | None


class CpiSample(PriceResult):
    calendarNotes: list[CalendarNote]
    referenceMonth: str
    releasedAt: UtcDatetime
    url: HttpUrl
    actual: CpiEvidence | None
    revisions: list[CpiEvidence]
    vintage: CpiEvidence | None
    expectation: CpiEvidence | None
    surprisePp: FiniteFloat | None
    surpriseClass: Surprise | None
    missingReason: str | None


class WalkForward(BaseModel):
    nEvaluated: int
    minHistory: int
    meanAbsoluteErrorRatio: FiniteFloat | None


class CpiSummary(BaseModel):
    walkForward: WalkForward | None
    horizon: CpiHorizon
    medianSoxxReturnRatio: FiniteFloat | None
    medianQqqReturnRatio: FiniteFloat | None
    medianExcessReturnRatio: FiniteFloat | None
    wins: int
    winRate: FiniteFloat | None
    winRateLow: FiniteFloat | None
    winRateHigh: FiniteFloat | None
    nReady: int
    nPending: int
    nMissingQuote: int
    nMissingActual: int
    nMissingExpectation: int


class CpiGroup(BaseModel):
    surpriseClass: Surprise
    summaries: list[CpiSummary]


class CpiCoverage(BaseModel):
    nActual: int
    nExpectation: int
    nEligible: int
    missingMonths: list[str]
    exclusions: dict[str, int]


class CpiStudyResult(BaseModel):
    asOf: UtcDatetime
    startMonth: str
    endMonth: str
    mode: Mode
    metric: Metric
    expectationKind: Kind
    provider: str
    studyType: Literal["event_reaction"] = "event_reaction"
    priceBasis: Literal["historical_adjusted_event_study"] = "historical_adjusted_event_study"
    expectedSamples: int
    samples: list[CpiSample]
    summaries: list[CpiSummary]
    groupSummaries: list[CpiGroup]
    excludedReleases: list[CpiExcludedRelease]
    pendingReleases: list[CpiPlan]
    missingQuoteMonths: list[str]
    coverage: CpiCoverage
    sources: list[CpiSourceStatus]


def _evidence(item: Value | Snapshot) -> CpiEvidence:
    if isinstance(item, Snapshot):
        return CpiEvidence(
            id=item.id, source=item.provider, sourceUrl=item.source_url, rawHash=item.raw_hash,
            knownAt=item.known_at, capturedAt=item.captured_at, publishedAt=item.published_at,
            timePrecision=item.time_precision, vintageDate=None, quality=item.quality, valuePp=item.value_pp,
            missingReason=None, evidenceNote=item.evidence_note,
        )
    return CpiEvidence(
        id=item.id, source=item.source, sourceUrl=item.source_url, rawHash=item.content_hash,
        knownAt=item.known_at, capturedAt=item.fetched_at, publishedAt=item.known_at,
        timePrecision="date" if item.vintage_date else "instant" if item.known_at else "unknown",
        vintageDate=item.vintage_date, quality=item.value_kind, valuePp=item.value_pp,
        missingReason=item.missing_reason, evidenceNote=item.evidence,
    )


def _calendar_notes(store: "ResearchStore", at: datetime) -> list[CalendarNote]:
    batch = store.calendar_before(at)
    if batch is None:
        return []
    report_id, archived, calendar = batch
    day = at.astimezone(NEW_YORK).date()
    notes = []
    for item in calendar:
        scheduled_day = item.scheduledAt.astimezone(NEW_YORK).date() if item.scheduledAt else item.date
        if scheduled_day == day and not re.search(r"\b(?:CPI|consumer price index)\b", item.title, re.I):
            notes.append(CalendarNote(title=item.title, source=item.source, url=item.url, reportId=report_id,
                                      archivedAt=archived, scheduledAt=item.scheduledAt))
    return notes


def _sample(
    event: Release, snapshots: list[Snapshot], request: CpiStudyRequest, prices: PriceResult, notes: list[CalendarNote],
) -> CpiSample:
    released = event.released_at
    assert released is not None
    expected, reason = select_snapshot(snapshots, released_at=released, metric=request.metric, kind=request.expectationKind,
                                       provider=request.provider, mode=request.mode)
    values = [v for v in event.values if v.metric == request.metric]
    actual = next((v for v in values if v.value_kind == "initial" and v.known_at and v.known_at <= released), None)
    last = actual.value_pp if actual else None
    if request.mode == "as_operated" and actual and actual.fetched_at > released:
        actual = None
        reason = "not_captured_at_release"
    # Table A repeats earlier months. Only changes relative to the last published figure are revisions.
    revisions, vintage = [], None
    for value in values:
        if value.value_kind == "revised" and value.value_pp != last:
            revisions.append(_evidence(value))
            last = value.value_pp
        if value.value_kind == "vintage_derived":
            vintage = _evidence(value)
    surprise = group = None
    if actual is None or actual.value_pp is None:
        reason = (actual.missing_reason if actual else None) or (
            "not_captured_at_release" if reason == "not_captured_at_release" else "missing_actual"
        )
    elif expected is not None:
        surprise = actual.value_pp - expected.value_pp
        if request.expectationKind == "nowcast":
            inline = abs(surprise) < Decimal("0.05")
        else:
            inline = actual.value_pp == expected.value_pp.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        group = "inline" if inline else "hot" if surprise > 0 else "cool"
    return CpiSample(
        referenceMonth=event.reference_month, releasedAt=released, url=event.source_url, calendarNotes=notes,
        actual=_evidence(actual) if actual else None, expectation=_evidence(expected) if expected else None,
        revisions=revisions, vintage=vintage, surprisePp=surprise, surpriseClass=group, missingReason=reason,
        **prices.model_dump(),
    )


def _walk_forward(samples: list[CpiSample], horizon: CpiHorizon) -> WalkForward:
    # An expanding, fixed median benchmark for adjusted labels. Never use the
    # test event itself or a prior event whose target has not yet closed.
    min_history = 10
    errors, history = [], []
    for sample in samples:  # ordered by actual release, not reference month
        move = next((r for r in sample.returns if r.horizon == horizon), None)
        if not move:
            continue
        day = sample.releasedAt.astimezone(NEW_YORK).date()
        mature = [value for target, value in history if target < day]
        if len(mature) >= min_history:
            errors.append(abs(move.excessReturnRatio - median(mature)))
        target = next(w.targetDate for w in sample.windows if w.horizon == horizon)
        history.append((target, move.excessReturnRatio))
    return WalkForward(minHistory=min_history, nEvaluated=len(errors),
                       meanAbsoluteErrorRatio=fmean(errors) if errors else None)


def _summaries(samples: list[CpiSample], mode: Mode) -> list[CpiSummary]:
    result = []
    for horizon in (0, 1, 5):
        statuses = Counter(w.status for s in samples for w in s.windows if w.horizon == horizon)
        moves = [r for s in samples for r in s.returns if r.horizon == horizon]
        n = len(moves)
        wins = sum(r.excessReturnRatio > 0 for r in moves)
        rate = low = high = None
        if n and mode != "exploratory":
            rate = wins / n
            z = 1.959963984540054
            center = (wins + z * z / 2) / (n + z * z)
            margin = z * sqrt(wins * (1 - rate) + z * z / 4) / (n + z * z)
            low, high = max(0, center - margin), min(1, center + margin)
        result.append(CpiSummary(
            walkForward=_walk_forward(samples, horizon) if mode == "strict_archive" else None,
            horizon=horizon, wins=wins, nReady=n, winRate=rate, winRateLow=low, winRateHigh=high,
            medianSoxxReturnRatio=median(r.soxxReturnRatio for r in moves) if n else None,
            medianQqqReturnRatio=median(r.qqqReturnRatio for r in moves) if n else None,
            medianExcessReturnRatio=median(r.excessReturnRatio for r in moves) if n else None,
            nPending=statuses["pending"], nMissingQuote=statuses["missing_quote"],
            nMissingExpectation=sum(s.expectation is None for s in samples),
            nMissingActual=sum(s.actual is None or s.actual.valuePp is None for s in samples),
        ))
    return result


class CpiReplay:
    def __init__(self, store: "ResearchStore", sync: "CpiSync", clock: Callable[[], datetime]):
        self.store = store
        self.sync = sync
        self.clock = clock

    def _inputs(self, start: str, end: str, cutoff: datetime, mode: Mode):
        events = [r for r in self.store.cpi_releases(cutoff, operated=mode == "as_operated")
                  if start <= r.reference_month <= end]
        issued, plans, excluded = [], [], []
        for event in events:
            base = {"referenceMonth": event.reference_month, "url": event.source_url}
            if event.status == "scheduled":
                plans.append(CpiPlan(**base, scheduledAt=event.scheduled_at))
            elif event.status != "released":
                excluded.append(CpiExcludedRelease(**base, reason=event.status))
            elif event.time_precision != "instant" or event.released_at is None:
                excluded.append(CpiExcludedRelease(**base, reason="unknown_release_time"))
            elif event.released_at <= cutoff:
                issued.append(event)
        issued.sort(key=lambda e: (e.released_at, e.id))
        recorded = {r.reference_month for r in events}
        missing = []
        month = start
        current = cutoff.astimezone(NEW_YORK).strftime("%Y-%m")
        while month <= end and month < current:
            if month not in recorded:
                missing.append(month)
            month = month_offset(month, 1)
        forecasts = {r.id: self.store.cpi_snapshots(r.id) for r in issued}
        notes = {r.id: _calendar_notes(self.store, r.released_at) for r in issued}
        return issued, plans, excluded, missing, forecasts, notes

    async def run(self, request: CpiStudyRequest, cutoff: datetime) -> CpiStudyResult:
        start, end = request.bounds(cutoff)
        issued, plans, excluded, missing, forecasts, notes = await run_in_threadpool(
            self._inputs, start, end, cutoff, request.mode,
        )
        prices = await study_prices(issued, cutoff, self.store, self.clock, offline=self.sync.offline)
        samples = [_sample(event, forecasts[event.id], request, prices[event.id], notes[event.id]) for event in issued]
        groups = [CpiGroup(surpriseClass=group, summaries=_summaries(
            [s for s in samples if s.surpriseClass == group], request.mode,
        )) for group in ("hot", "inline", "cool")]
        return CpiStudyResult(
            asOf=cutoff, startMonth=start, endMonth=end, metric=request.metric, provider=request.provider,
            expectationKind=request.expectationKind, mode=request.mode, expectedSamples=len(issued), samples=samples,
            summaries=_summaries(samples, request.mode), groupSummaries=groups, pendingReleases=plans,
            excludedReleases=excluded, sources=await run_in_threadpool(self.sync.statuses),
            missingQuoteMonths=[s.referenceMonth for s in samples if any(w.status == "missing_quote" for w in s.windows)],
            coverage=CpiCoverage(
                nActual=sum(s.actual is not None and s.actual.valuePp is not None for s in samples),
                nExpectation=sum(s.expectation is not None for s in samples),
                nEligible=sum(s.surprisePp is not None for s in samples), missingMonths=missing,
                exclusions=Counter(s.missingReason for s in samples if s.missingReason),
            ),
        )
