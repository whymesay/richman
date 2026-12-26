import asyncio
import csv
import sqlite3
import os
import secrets
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from functools import cache
from io import StringIO
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, SecretStr, ValidationError

from . import news_archive
from .alphapilot import (
    DailyHistory, FinancialHistory, IndexName, IndexSnapshot, Market, daily_history, financial_history, index_snapshot,
)
from .vendor_config import demo_data_enabled
from .research_analysis import TOPICS
from .research_agent_quality import reviewed_detail
from .credentials import ApiCredential, CredentialProvider
from .exchange_rates import FxCurrency, FxReference
from .integrations import IntegrationEdit, IntegrationView, InvalidIntegration
from .market import DISPLAY_SESSIONS, NEW_YORK, MarketPhase, equity_calendar, equity_window
from .models import ApiError, DailyBar, ExtendedSession, Overview, SourceMeta, UtcDatetime
from .polymarket import PredictionMarkets, get_prediction_markets
from .polymarket_source import UpstreamUnavailable
from .research import ResearchEngine, next_run
from .research_analysis import BENCHMARK_ID, BTC_ID, MACRO_NAMES, current_mark_status
from .research_cpi import CpiRange, CpiStudyRequest, CpiStudyResult, CpiSyncResult
from .research_csv import unescape_text
from .research_earnings_archive import EarningsCalendar
from .research_earnings_study import EarningsSurpriseResult, earnings_surprise_study
from .research_metrics import (
    BacktestResult, EventStudy, PortfolioAnalysis, PortfolioPosition, Prediction, PredictionDraft, PredictionEvaluation,
    PredictionStats, PredictionStatus, analyze_portfolio, event_study, pending_prediction_status, prediction_baseline,
    prediction_close_at, prediction_window, summarize_predictions, trailing_completed_closes,
)
from .research_models import (
    AgentAutomationPolicy, AgentAutomationStatus, AgentProbeRequest, AgentProbeResult,
    AgentTaskMonitor, AgentTaskRequest, AgentTaskResult,
    AgentToolDefinition, AgentTopicFilter, AnswerFavorite, AnswerPage,
    CalendarSubscriptionsEdit, Claim, CounterEvidenceDecision, EvidenceItem, FinancialEvent, Input, MarkStatus, ModelDiagnostic,
    Monitor, MonitorDraft, MonitorEdit, Nature, PlanInput, ReportClaimRef, ReportSummary, ResearchPeriod, ResearchQuery,
    ResearchReport, RunRecord, RunRequest, SavedCounterEvidenceDecision, SourceSettings, Thesis, ThesisDraft, ThesisEdit,
    WatchlistEntry, WorkspaceResult,
)
from .research_positions import (
    OperationPage, PositionConflict, PositionImportPreview, PositionLedger, PositionOperation, PositionTrade, preview_import,
)
from .research_query import InvalidWorkspaceDateRange
from .research_risk import RiskReview, portfolio_review
from .research_screener import ResearchScreener, build_screener
from .research_sources import GDELT_MACRO_SOURCE, CalendarRelease, FundamentalFact, MacroSeries
from .research_store import ArchiveFilters, ArchivePage, ResearchConflict
from .research_tasks import AgentRetryRejected, AgentUnavailable, ResearchTaskManager
from .research_tools import build_research_tool_registry


router = APIRouter(prefix="/api/v1/research", tags=["Research terminal"])


def engine_from(request: Request) -> ResearchEngine:
    return request.app.state.research


Engine = Annotated[ResearchEngine, Depends(engine_from)]
Markets = Annotated[PredictionMarkets, Depends(get_prediction_markets)]


@router.get("/news")
def archived_news(engine: Engine, response: Response, q: Annotated[str, Query(max_length=150)] = "",
                  instrument: Annotated[str, Query(max_length=80)] = "",
                  source: Annotated[str, Query(max_length=120)] = "", topic: str = "",
                  start: date | None = None, end: date | None = None, state: news_archive.State | None = None,
                  offset: Annotated[int, Query(ge=0, le=100000000)] = 0) -> news_archive.ArticlePage:
    if (start and end and start > end) or (topic and topic not in TOPICS) or "\x00" in q:
        raise HTTPException(422, detail="invalid_news_filter")
    response.headers["Cache-Control"] = "no-store"
    return news_archive.search(engine.news_archive, q, instrument, source, topic, start, end, state, offset)


@router.post("/news/check-addresses", summary="Recheck failed article hosts using local DNS without fetching content")
def check_news_addresses(engine: Engine, batch: news_archive.RetryPage) -> news_archive.AddressReview:
    try:
        return engine.news_archive.check_addresses(batch)
    except news_archive.Paused:
        raise HTTPException(409, detail="news_address_check_unavailable") from None


@router.post("/news/retry", summary="Queue failed metadata-only articles from one page, in display order")
def retry_news_page(engine: Engine, batch: news_archive.RetryPage) -> news_archive.RetrySummary:
    try:
        return engine.news_archive.retry_page(batch)
    except news_archive.Paused:
        raise HTTPException(409, detail="news_retry_unavailable") from None


@router.get("/news/{article_id}")
def archived_article(engine: Engine, response: Response, article_id: str,
                     version: Annotated[str | None, Query(pattern=r"^[1-9][0-9]{0,18}$")] = None) -> news_archive.ArticleDetail:
    response.headers["Cache-Control"] = "no-store"
    item = news_archive.detail(engine.news_archive, article_id, version)
    if not item:
        raise HTTPException(404, detail="news_version_not_found")
    return item


@router.post("/news/{article_id}/retry", status_code=204)
def retry_article(engine: Engine, article_id: str) -> None:
    try:
        if not engine.news_archive.retry(article_id):
            raise HTTPException(404, detail="news_article_not_found")
    except news_archive.Paused:
        raise HTTPException(409, detail="news_retry_unavailable") from None


def task_manager_from(request: Request) -> ResearchTaskManager:
    return request.app.state.agent_tasks


TaskManager = Annotated[ResearchTaskManager, Depends(task_manager_from)]
ARCHIVE_PAGINATION = {200: {"headers": {
    "Previous-Cursor": {"description": "Cursor for the previous page", "schema": {"type": "string"}},
    "Next-Cursor": {"description": "Cursor for the next page", "schema": {"type": "string"}},
}}}


def _archive_filters(
    start: Annotated[date | None, Query(description="First date in UTC, inclusive")] = None,
    end: Annotated[date | None, Query(description="Last date in UTC, inclusive")] = None,
    instrument: str | None = None, thesis: str | None = None, task: str | None = None,
    cursor: Annotated[str | None, Query(max_length=180, description="Cursor from a page with the same filters")] = None,
) -> ArchiveFilters:
    if start is not None and end is not None and start > end:
        raise HTTPException(422, "invalid_archive_date_range")
    if cursor is None:
        return ArchiveFilters(start, end, instrument, thesis, task)
    try:
        direction, at, entry_id = cursor.split("/")
        if direction not in ("newer", "older") or not entry_id or datetime.fromisoformat(at).utcoffset() != timedelta(0):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "invalid_archive_cursor") from None
    return ArchiveFilters(start, end, instrument, thesis, task, (at, entry_id), direction == "newer")


ArchiveQuery = Annotated[ArchiveFilters, Depends(_archive_filters)]


def _archive_items[Item](page: ArchivePage[Item], response: Response) -> list[Item]:
    if page.previous is not None:
        response.headers["Previous-Cursor"] = "/".join(("newer", *page.previous))
    if page.next is not None:
        response.headers["Next-Cursor"] = "/".join(("older", *page.next))
    return page.items


def _instrument(engine: ResearchEngine, instrument: str) -> None:
    if instrument not in engine.instruments:
        raise HTTPException(404, "instrument_not_found")


def _thesis(engine: ResearchEngine, thesis_id: str) -> None:
    if not engine.store.thesis(thesis_id):
        raise HTTPException(404, "thesis_not_found")


def _evidence(engine: ResearchEngine, ids: list[str], report_id: str | None = None) -> None:
    if set(ids) != {item.id for item in engine.store.evidence(ids, report_id=report_id)}:
        raise HTTPException(422, "unknown_research_evidence")


def _archived_report(engine: ResearchEngine, report_id: str) -> ResearchReport:
    result = engine.store.report(report_id)
    if result is None:
        raise HTTPException(404, "report_not_found")
    return result


def _claim(engine: ResearchEngine, source: ReportClaimRef) -> Claim:
    reading = _archived_report(engine, source.reportId).reading
    items = reading.summary if source.section == "summary" else reading.nextChecks
    if source.claimIndex >= len(items):
        raise HTTPException(404, "research_claim_not_found")
    return items[source.claimIndex]


class ResearchStatus(BaseModel):
    reportId: str | None
    runningPeriod: ResearchPeriod | None
    freshnessCheckedAt: UtcDatetime
    markStatuses: dict[str, MarkStatus]


ReportScope = ResearchPeriod | Literal["auto"]


def _report_period(period: ReportScope | None, now: datetime) -> ResearchPeriod | None:
    # Only the live dashboard opts into the exchange clock. Unfiltered archive readers still see the latest run.
    if period == "auto":
        return None if demo_data_enabled() else equity_window(now).phase
    return period


@router.get("/status")
def research_status(engine: Engine, period: ReportScope | None = None) -> ResearchStatus:
    now = engine.now().astimezone(UTC)
    report_id, marks, running_period = engine.store.latest_report_status(_report_period(period, now), now)
    statuses = {mark.id: current for mark in marks if (current := current_mark_status(mark, now)) is not None}
    return ResearchStatus(reportId=report_id, runningPeriod=running_period, freshnessCheckedAt=now, markStatuses=statuses)


@router.get("/overview")
def overview(engine: Engine, period: ReportScope | None = None) -> ResearchReport | None:
    now = engine.now().astimezone(UTC)
    report = engine.store.latest(_report_period(period, now))
    if report is None:
        return None
    marks = [mark.model_copy(update={"currentStatus": current_mark_status(mark, now)}) for mark in report.marks]
    return report.model_copy(update={"marks": marks, "freshnessCheckedAt": now})


class MarketSession(BaseModel):
    dataMode: Literal["live", "demo"]
    asOf: UtcDatetime
    phase: MarketPhase
    extended: ExtendedSession | None
    isOpen: bool
    opensAt: UtcDatetime
    closesAt: UtcDatetime
    nextOpen: UtcDatetime
    nextChangeAt: UtcDatetime
    lastClose: UtcDatetime
    previousSessionClose: UtcDatetime


@router.get("/session", summary="US equity regular trading session and next open")
def market_session(engine: Engine) -> MarketSession:
    now = engine.now().astimezone(UTC)
    window = equity_window(now)
    opens, closes = window.opens, window.closes
    calendar = equity_calendar(opens.year)
    previous = calendar.previous_session(opens.date().isoformat())
    previous_close = calendar.session_close(previous).to_pydatetime()
    return MarketSession(
        dataMode="demo" if demo_data_enabled() else "live",
        asOf=now, phase=window.phase, extended=window.extended, isOpen=window.phase == "intraday",
        opensAt=opens, closesAt=closes, lastClose=previous_close if now < closes else closes,
        previousSessionClose=previous_close, nextOpen=window.next_open, nextChangeAt=window.next_change,
    )


@router.get("/fx", summary="Reference rates per US dollar, for display only")
def exchange_rates(engine: Engine, quote: FxCurrency = "CNY") -> FxReference:
    return engine.fx.reference(quote)


class ArchivedChart(BaseModel):
    reportId: str
    snapshotId: str
    instrumentId: str
    source: str
    bars: list[DailyBar]


@router.get("/chart/{instrument_id}", summary="Completed daily bars from one archived research report")
def archived_chart(engine: Engine, instrument_id: str, report_id: Annotated[str, Query(alias="reportId")]) -> ArchivedChart:
    report = _archived_report(engine, report_id)
    snapshot = engine.store.report_snapshot(report.id, instrument_id)
    if snapshot is None:
        raise HTTPException(404, "report_instrument_not_found")
    cutoff = min(engine.now(), report.createdAt)
    bars = trailing_completed_closes(snapshot, cutoff, DISPLAY_SESSIONS)
    return ArchivedChart(reportId=report.id, snapshotId=snapshot.snapshotId, instrumentId=instrument_id,
                         source=snapshot.marketMeta.source, bars=bars)


@router.get("/screener")
def screener(
    engine: Engine, report_id: Annotated[str | None, Query(alias="reportId")] = None,
) -> ResearchScreener:
    report = engine.store.latest() if report_id is None else _archived_report(engine, report_id)
    snapshots = engine.store.snapshots(report.id, for_screen=True) if report else {}
    watched = engine._watched_assets() if report_id is None else []
    return build_screener(report, snapshots, engine.instruments, watched, engine.now())


def _earnings_dates(start: date | None, end: date | None) -> None:
    if start is not None and end is not None and start > end:
        raise HTTPException(422, "invalid_archive_date_range")


def _equity_instrument(engine: ResearchEngine, instrument: str) -> None:
    _instrument(engine, instrument)
    if engine.instruments[instrument].assetClass != "equity":
        raise HTTPException(422, "earnings_equity_required")


@router.get("/earnings")
def earnings_calendar(engine: Engine, start: date | None = None, end: date | None = None, instrument: str | None = None) -> EarningsCalendar:
    _earnings_dates(start, end)
    if instrument is not None:
        _equity_instrument(engine, instrument)
    return engine.earnings.calendar(start, end, instrument)


@router.post("/earnings/refresh")
def refresh_earnings_calendar(engine: Engine) -> EarningsCalendar:
    return engine.refresh_earnings_calendar()


@router.get("/earnings/study")
def earnings_study(
    engine: Engine, instrument: str, split_date: Annotated[date, Query(alias="splitDate")],
    start: date | None = None, end: date | None = None,
    horizon: Annotated[int, Query(ge=1, le=60)] = 5,
    fee_bps_per_side: Annotated[float, Query(alias="feeBpsPerSide", ge=0, le=10_000)] = 0,
) -> EarningsSurpriseResult:
    _equity_instrument(engine, instrument)
    _earnings_dates(start, end)
    now = engine.now()
    if split_date >= now.astimezone(NEW_YORK).date():
        raise HTTPException(422, "earnings_split_not_in_past")
    events = engine.earnings.study_events(instrument)
    snapshot = engine.store.snapshot(instrument)
    if snapshot is None and events:
        snapshot = engine._snapshot(instrument)
    return earnings_surprise_study(instrument, snapshot, events, horizon=horizon, split_date=split_date, now=now,
                                   fee_bps_per_side=fee_bps_per_side, demo=engine.earnings.demo, start=start, end=end)


@router.post("/run", status_code=201)
async def run(request: RunRequest, engine: Engine, markets: Markets) -> ResearchReport:
    try:
        report = await engine.run(request.period, markets)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    if report is None:
        raise HTTPException(503, "research_unavailable")
    return report


@router.get("/history", responses=ARCHIVE_PAGINATION)
def history(
    engine: Engine, filters: ArchiveQuery, response: Response, limit: Annotated[int, Query(ge=1, le=200)] = 60,
) -> list[ReportSummary]:
    return _archive_items(engine.store.search_history(limit, filters), response)


@router.get("/history/{report_id}")
def report(report_id: str, engine: Engine) -> ResearchReport:
    return _archived_report(engine, report_id)


@router.get("/evidence/{evidence_id}")
def evidence(
    evidence_id: str, engine: Engine, report_id: Annotated[str | None, Query(alias="reportId")] = None,
) -> EvidenceItem:
    items = engine.store.evidence([evidence_id], report_id=report_id)
    if not items:
        raise HTTPException(404, "research_evidence_not_found")
    return items[0]


@router.get("/events", responses=ARCHIVE_PAGINATION)
def events(
    engine: Engine, filters: ArchiveQuery, response: Response, q: Annotated[str, Query(max_length=120)] = "",
    nature: Nature | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[FinancialEvent]:
    return _archive_items(engine.store.search_events(limit, filters, q=q, nature=nature), response)


@router.get("/events/{event_id}")
def event(event_id: str, engine: Engine) -> FinancialEvent:
    item = engine.store.event(event_id)
    if item is None:
        raise HTTPException(404, "research_event_not_found")
    return item


def _verify_thesis(draft: ThesisDraft, engine: ResearchEngine) -> None:
    for instrument in draft.instruments:
        _instrument(engine, instrument)
    references = defaultdict(list)
    for item in draft.evidence:
        references[item.reportId].append(item.evidenceId)
    for report_id, ids in references.items():
        _evidence(engine, ids, report_id)


def _counter_evidence_decision(
    engine: ResearchEngine, thesis_id: str, revision: int, decision: CounterEvidenceDecision,
) -> SavedCounterEvidenceDecision:
    source = decision.source
    report = _archived_report(engine, source.reportId)
    review = next((item for item in report.theses if item.thesisId == thesis_id), None)
    hypothesis = next((item for item in review.hypothesisReviews if item.hypothesisIndex == source.hypothesisIndex), None) if review else None
    if hypothesis is None or source.matchIndex >= len(hypothesis.invalidationMatches):
        raise HTTPException(404, "counter_evidence_not_found")
    match = hypothesis.invalidationMatches[source.matchIndex]
    current = engine.store.thesis(thesis_id)
    if current is None:
        raise HTTPException(404, "thesis_not_found")
    if current.revision != revision:
        raise HTTPException(409, "thesis_changed")
    if source.hypothesisIndex >= len(current.hypotheses):
        raise HTTPException(409, "counter_evidence_outdated")
    saved = current.hypotheses[source.hypothesisIndex]
    if saved.text != hypothesis.text or match.text not in saved.invalidation:
        raise HTTPException(409, "counter_evidence_outdated")
    return SavedCounterEvidenceDecision(**decision.model_dump(), hypothesisText=hypothesis.text, match=match)


@router.get("/theses")
def theses(engine: Engine) -> list[Thesis]:
    return engine.store.theses()


@router.post("/theses", status_code=201)
def create_thesis(draft: ThesisDraft, engine: Engine) -> Thesis:
    _verify_thesis(draft, engine)
    return engine.store.save_thesis(draft, engine.now())


@router.get("/theses/{thesis_id}/history")
def thesis_history(thesis_id: str, engine: Engine) -> list[Thesis]:
    _thesis(engine, thesis_id)
    return engine.store.revisions(thesis_id)


@router.put("/theses/{thesis_id}")
def update_thesis(thesis_id: str, draft: ThesisEdit, engine: Engine) -> Thesis:
    _verify_thesis(draft, engine)
    decision = (_counter_evidence_decision(engine, thesis_id, draft.revision, draft.counterEvidenceDecision)
                if draft.counterEvidenceDecision else None)
    try:
        return engine.store.save_thesis(draft, engine.now(), thesis_id, decision=decision)
    except KeyError:
        raise HTTPException(404, "thesis_not_found") from None
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None


@router.get("/monitors")
def monitors(engine: Engine) -> list[Monitor]:
    return engine.store.monitors()


@router.post("/monitors/plan")
def plan_monitor(request: PlanInput, engine: Engine) -> MonitorDraft:
    return engine.plan(request.prompt)


class MonitorSchedule(BaseModel):
    automatic: bool
    asOf: UtcDatetime
    upcoming: list[UtcDatetime]


def _verify_interval(draft: MonitorDraft) -> None:
    if draft.trigger == "intraday" and draft.intervalMinutes > 390:
        raise HTTPException(422, "intraday_interval_too_long")


@router.get("/monitors/schedule", summary="Preview three scheduled checks without creating a task")
def monitor_schedule(
    engine: Engine, trigger: Literal["interval", "premarket", "intraday", "close", "weekly", "signal"],
    intervalMinutes: Annotated[int, Query(ge=15, le=10_080)] = 240,
) -> MonitorSchedule:
    draft = MonitorDraft(name="preview", trigger=trigger, intervalMinutes=intervalMinutes)
    _verify_interval(draft)
    now = engine.now()
    upcoming = []
    cursor = now
    for _ in range(3):
        cursor = next_run(draft, cursor)
        upcoming.append(cursor)
    return MonitorSchedule(automatic=engine.automatic, asOf=now, upcoming=upcoming)


def _verify_monitor(draft: MonitorDraft, engine: ResearchEngine) -> None:
    _verify_interval(draft)
    for instrument in draft.instruments:
        _instrument(engine, instrument)
    if draft.thesisId:
        _thesis(engine, draft.thesisId)
    tracking = draft.polymarketTracking
    if tracking is None:
        if draft.probabilityOutcome not in ("Yes", "No"):
            raise HTTPException(422, "probability_outcome_must_be_yes_or_no")
        if draft.trigger == "probability" and not (draft.conditionId or engine.condition):
            raise HTTPException(422, "probability_market_required")
    else:
        if draft.trigger != "probability":
            raise HTTPException(422, "polymarket_tracking_requires_probability_trigger")
        if draft.conditionId is None:
            raise HTTPException(422, "probability_market_required")
        if draft.instruments and tracking.associationReason is None:
            raise HTTPException(422, "polymarket_association_reason_required")
        if not draft.instruments and tracking.associationReason is not None:
            raise HTTPException(422, "polymarket_association_instruments_required")
        if tracking.mode == "rolling_hour" and draft.intervalMinutes > 60:
            raise HTTPException(422, "polymarket_rolling_interval_too_long")
    if draft.sourceClaim is not None:
        _claim(engine, draft.sourceClaim)


async def _resolve_tracking[Draft: MonitorDraft](
    draft: Draft, engine: ResearchEngine, markets: PredictionMarkets, current: Monitor | None = None,
) -> Draft:
    tracking = draft.polymarketTracking
    condition = draft.conditionId
    if tracking is None or condition is None:
        return draft
    previous = current.polymarketTracking if current is not None else None
    if (current is not None and previous is not None and condition == current.conditionId
            and draft.probabilityOutcome.casefold() == current.probabilityOutcome.casefold()
            and (current.enabled or not draft.enabled)):
        outcome = current.probabilityOutcome
        end = previous.marketEndUtc
    else:
        try:
            async with asyncio.timeout(12):
                detail = await markets.probability_detail(condition, draft.probabilityOutcome)
        except (UpstreamUnavailable, TimeoutError):
            raise HTTPException(503, "probability_upstream_unavailable") from None
        if detail is None:
            raise HTTPException(404, "probability_market_not_found")
        end = detail.marketEndUtc
        if detail.tradingStatus == "closed" or detail.resolutionStatus == "settled" or (end is not None and end <= engine.now()):
            raise HTTPException(409, "probability_market_closed")
        if detail.tradingStatus != "open":
            raise HTTPException(503, "probability_upstream_unavailable")
        outcome = next((label for label in detail.outcomeLabels if label.casefold() == draft.probabilityOutcome.casefold()), None)
        if outcome is None:
            raise HTTPException(422, "probability_outcome_unavailable")
    return draft.model_copy(update={
        "probabilityOutcome": outcome,
        "polymarketTracking": tracking.model_copy(update={"marketEndUtc": end}),
    })


@router.post("/monitors", status_code=201)
async def create_monitor(draft: MonitorDraft, engine: Engine, markets: Markets) -> Monitor:
    await run_in_threadpool(_verify_monitor, draft, engine)
    draft = await _resolve_tracking(draft, engine, markets)
    return await run_in_threadpool(engine.store.save_monitor, draft, next_run(draft, engine.now()))


@router.put("/monitors/{monitor_id}")
async def update_monitor(monitor_id: str, draft: MonitorEdit, engine: Engine, markets: Markets) -> Monitor:
    current = await run_in_threadpool(engine.store.monitor, monitor_id)
    if current is None:
        raise HTTPException(404, "monitor_not_found")
    if draft.revision != current.revision:
        raise HTTPException(409, "monitor_changed")
    if current.polymarketTracking is not None and "polymarketTracking" not in draft.model_fields_set:
        if (draft.trigger != current.trigger or draft.conditionId != current.conditionId
                or set(draft.instruments) != set(current.instruments)):
            raise HTTPException(422, "polymarket_tracking_update_required")
        updates = {"polymarketTracking": current.polymarketTracking}
        if "probabilityOutcome" not in draft.model_fields_set:
            updates["probabilityOutcome"] = current.probabilityOutcome
        draft = draft.model_copy(update=updates)
    await run_in_threadpool(_verify_monitor, draft, engine)
    draft = await _resolve_tracking(draft, engine, markets, current)
    try:
        return await run_in_threadpool(engine.store.save_monitor, draft, next_run(draft, engine.now()), monitor_id)
    except KeyError:
        raise HTTPException(404, "monitor_not_found") from None
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None


@router.post("/monitors/{monitor_id}/run", status_code=201)
async def run_monitor(monitor_id: str, engine: Engine, markets: Markets) -> ResearchReport:
    monitor = engine.store.monitor(monitor_id)
    if not monitor:
        raise HTTPException(404, "monitor_not_found")
    try:
        result = await engine.run(monitor.period, markets, monitor)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    if result is None:
        raise HTTPException(503, "research_unavailable")
    return result


@router.get("/runs")
def runs(engine: Engine) -> list[RunRecord]:
    return engine.store.runs()


@router.get("/settings")
def settings(engine: Engine) -> SourceSettings:
    return engine.settings()


_ALPHAPILOT_ERRORS = {
    409: {"model": ApiError, "description": "Offline mode (alphapilot_offline)."},
    502: {"model": ApiError, "description": "Partition unavailable (alphapilot_unavailable)."},
}


def _read_alphapilot[T](read: Callable[[], T]) -> T:
    if demo_data_enabled():
        raise HTTPException(409, "alphapilot_offline")
    try:
        return read()
    except ValueError:
        raise HTTPException(422, "invalid_alphapilot_query") from None
    except OSError:
        raise HTTPException(502, "alphapilot_unavailable") from None


@router.get("/alphapilot/daily", responses=_ALPHAPILOT_ERRORS)
def alphapilot_daily(market: Market, symbol: str, year: int, engine: Engine) -> DailyHistory:
    return _read_alphapilot(lambda: daily_history(market, symbol, year, engine.now()))


@router.get("/alphapilot/financials", responses=_ALPHAPILOT_ERRORS, summary="US financial facts by UTC filing year")
def alphapilot_financials(symbol: str, year: int, engine: Engine,
                          as_of: Annotated[date | None, Query(alias="asOf")] = None) -> FinancialHistory:
    return _read_alphapilot(lambda: financial_history(symbol, year, as_of, engine.now()))


@router.get("/alphapilot/index-members", responses=_ALPHAPILOT_ERRORS, summary="US index membership on a given date")
def alphapilot_members(index: IndexName, as_of: Annotated[date, Query(alias="asOf")], engine: Engine) -> IndexSnapshot:
    return _read_alphapilot(lambda: index_snapshot(index, as_of, engine.now()))


class FeedOrderEdit(Input):
    vendors: list[str] | None
    previous: list[str] | None


@router.put("/settings/feeds/{feed}", status_code=204, responses={
    409: {"model": ApiError, "description": "Order unavailable (feed_order_locked) or superseded (feed_order_changed)."},
    422: {"model": ApiError, "description": "Invalid order for this market (invalid_feed_order)."},
    503: {"model": ApiError, "description": "Preference storage unavailable (feed_storage_unavailable)."},
})
def save_feed_order(feed: str, edit: FeedOrderEdit, engine: Engine) -> None:
    try:
        engine.save_feed(feed, edit.vendors, edit.previous)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    except ValueError:
        raise HTTPException(422, "invalid_feed_order") from None
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "feed_storage_unavailable") from None


@router.put("/settings/calendars", status_code=204, responses={
    409: {"model": ApiError, "description": "Duplicate subscription (calendar_subscription_duplicate) or stale revision (calendar_subscriptions_changed)."},
    503: {"model": ApiError, "description": "Calendar storage unavailable (calendar_storage_unavailable)."},
})
def save_calendar_subscriptions(edit: CalendarSubscriptionsEdit, engine: Engine) -> None:
    if len({subscription.source for subscription in edit.subscriptions}) != len(edit.subscriptions):
        raise HTTPException(409, "calendar_subscription_duplicate")
    try:
        engine.store.save_calendar_subscriptions(edit.subscriptions, edit.revision)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "calendar_storage_unavailable") from None


class CredentialInput(Input):
    key: SecretStr
    secret: SecretStr | None = None


class _CredentialRoute(APIRoute):
    """Keep sensitive request bodies out of FastAPI validation errors."""

    invalid_input = "invalid_credentials"
    storage_error = "credential_storage_unavailable"

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handle = super().get_route_handler()

        async def redact_errors(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError:
                raise HTTPException(422, self.invalid_input) from None
            except (OSError, sqlite3.Error):
                raise HTTPException(503, self.storage_error) from None

        return redact_errors


credential_router = APIRouter(prefix="/settings/credentials", route_class=_CredentialRoute, responses={
    422: {"model": ApiError, "description": "Invalid provider or credential input (invalid_credentials)."},
    503: {"model": ApiError, "description": "Credential storage is unavailable (credential_storage_unavailable)."},
})


def _valid_key(value: str) -> bool:
    return 0 < len(value) <= 4096 and all("!" <= char <= "~" for char in value)


@credential_router.put("/{provider}", status_code=204)
def save_credential(provider: CredentialProvider, value: CredentialInput, engine: Engine) -> None:
    key = value.key.get_secret_value().strip()
    secret = value.secret.get_secret_value().strip() if value.secret is not None else ""
    if not _valid_key(key) or (provider == "alpaca" and not _valid_key(secret)) or (provider != "alpaca" and value.secret is not None):
        raise HTTPException(422, "invalid_credentials")
    engine.set_credential(provider, ApiCredential(key, secret))


@credential_router.delete("/{provider}", status_code=204)
def clear_credential(provider: CredentialProvider, engine: Engine) -> None:
    engine.set_credential(provider, None)


router.include_router(credential_router)


@router.get("/settings/integrations")
def integrations(engine: Engine, response: Response) -> IntegrationView:
    response.headers["Cache-Control"] = "no-store"
    return engine.integration_settings()


class _IntegrationRoute(_CredentialRoute):
    invalid_input = "invalid_integration"
    storage_error = "integration_storage_unavailable"


integration_router = APIRouter(route_class=_IntegrationRoute)


@integration_router.put("/settings/integrations", status_code=204, responses={
    409: {"model": ApiError, "description": "Settings changed (integrations_changed) or locked (integration_locked)."},
    422: {"model": ApiError, "description": "Invalid integration edit (invalid_integration or invalid_<field>)."},
    503: {"model": ApiError, "description": "Integration storage unavailable (integration_storage_unavailable)."},
})
def save_integrations(edit: IntegrationEdit, engine: Engine) -> None:
    try:
        engine.save_integrations(edit)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    except InvalidIntegration as error:
        raise HTTPException(422, str(error)) from None


router.include_router(integration_router)


@router.post("/settings/model-test")
async def test_model(engine: Engine) -> ModelDiagnostic:
    return await engine.test_model()


@router.post("/settings/watchlist", responses={
    404: {"model": ApiError, "description": "Unknown instrument (instrument_not_found)."},
    503: {"model": ApiError, "description": "Current daily bars unavailable (market_source_unavailable)."},
})
def add_watchlist_instrument(entry: WatchlistEntry, engine: Engine) -> SourceMeta:
    _instrument(engine, entry.instrumentId)
    source = engine.follow_instrument(entry.instrumentId)
    if source is None:
        raise HTTPException(503, "market_source_unavailable")
    return source


class MacroView(BaseModel):
    latestVintageDate: date
    macro: list[MacroSeries]
    calendar: list[CalendarRelease]
    statuses: list[SourceMeta]


def _latest_vintage_date(now: datetime) -> date:
    return now.astimezone(ZoneInfo("America/Chicago")).date() - timedelta(days=1)


@router.get("/macro")
def macro(engine: Engine) -> MacroView:
    batch = engine.store.source_batch()
    now = engine.now()
    today = now.astimezone(NEW_YORK).date()
    return MacroView(latestVintageDate=_latest_vintage_date(now), macro=batch.macro,
                     calendar=[item for item in batch.calendar if not item.instruments and item.date >= today],
                     statuses=[item for item in batch.statuses if item.source.startswith(("fred:", GDELT_MACRO_SOURCE, "calendar:"))])


@router.get("/macro/{series_id}")
def vintage(series_id: str, asOf: date, engine: Engine) -> MacroSeries:
    if asOf > _latest_vintage_date(engine.now()):
        raise HTTPException(422, "vintage_date_not_complete")
    try:
        return engine.sources.macro_at(series_id, asOf)
    except ValueError:
        raise HTTPException(404, "macro_series_not_found") from None


@router.get("/filings/{instrument}")
def filings(instrument: str, engine: Engine, asOf: date | None = None) -> list[FundamentalFact]:
    _instrument(engine, instrument)
    yesterday = engine.now().astimezone(NEW_YORK).date() - timedelta(days=1)
    if asOf and asOf > yesterday:
        raise HTTPException(422, "filing_date_not_complete")
    return engine.sources.fundamentals_at(instrument, asOf or yesterday)


@router.get("/workspace")
def workspace_history(
    engine: Engine, q: Annotated[str, Query(max_length=240)] = "", favorites: bool = False,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0, limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> AnswerPage:
    return engine.store.workspace_history(q.strip(), favorites, offset, limit)


@router.put("/workspace/{answer_id}/favorite")
def favorite_answer(answer_id: str, change: AnswerFavorite, engine: Engine) -> AnswerFavorite:
    if not engine.store.favorite_answer(answer_id, change.favorite):
        raise HTTPException(404, "workspace_answer_not_found")
    return change


@router.post("/workspace")
async def workspace(query: ResearchQuery, engine: Engine) -> WorkspaceResult:
    try:
        answer = await engine.query(query.question)
    except InvalidWorkspaceDateRange as exc:
        raise HTTPException(422, "invalid_workspace_date_range") from exc
    await run_in_threadpool(engine.store.save_workspace_answer, answer)
    return answer


@router.get("/agent/tools", response_model=list[AgentToolDefinition])
def agent_tools(engine: Engine) -> list[AgentToolDefinition]:
    """List the read-only tools available to the analyst executor."""
    return build_research_tool_registry(engine).definitions()


@router.post("/agent/tasks", status_code=202, response_model=AgentTaskResult,
             responses={503: {"model": ApiError, "description": "Agent model unavailable (agent_unavailable)."}})
async def run_agent_task(request: AgentTaskRequest, manager: TaskManager) -> AgentTaskResult:
    try:
        return await manager.submit(request)
    except AgentUnavailable:
        raise HTTPException(503, "agent_unavailable") from None


@router.get("/agent/tasks", response_model=AgentTaskMonitor)
async def monitor_agent_tasks(
    manager: TaskManager,
    status: str | None = Query(default=None),
    limit: int = Query(default=40, ge=1, le=100),
    compact: bool = Query(default=False, description="Omit queue evidence and steps. Include cited highlights and latest topics."),
    topicFilter: AgentTopicFilter = "all",
    topicPage: int = Query(default=1, ge=1, le=100000),
    topicHistory: str | None = Query(default=None, min_length=1, max_length=256,
                                     description="Show all assignments for an exact topic in the compact view."),
    topicReport: str | None = Query(default=None, min_length=1, max_length=256,
                                    description="Show only investigations linked to this archived report."),
) -> AgentTaskMonitor:
    if topicHistory is not None and topicReport is not None:
        raise HTTPException(422, "agent_topic_scope_conflict")
    if status is not None and status not in {"queued", "running", "completed", "failed", "needs_review", "cancelled"}:
        raise HTTPException(422, "invalid_agent_task_status")
    return await manager.monitor(limit=limit, status=status, compact=compact,
                                 topic_filter=topicFilter, topic_page=topicPage, topic_history=topicHistory,
                                 topic_report=topicReport)


def _require_agent_admin(request: Request) -> bool:
    expected = os.getenv("RICHMAN_AGENT_ADMIN_TOKEN", "").strip()
    if expected and not secrets.compare_digest(request.headers.get("X-Richman-Admin", "").encode(), expected.encode()):
        raise HTTPException(403, "agent_admin_required")
    return bool(expected)


def _local_agent_action(request: Request) -> None:
    from .research_claude_api import _local_action

    # In Compose the otherwise loopback-only UI connects through the nginx
    # container. Require both a verified administrator and the exact local
    # browser origin, never trust a client-supplied forwarded address.
    authenticated = _require_agent_admin(request)
    local_proxy = (authenticated and os.getenv("RICHMAN_AGENT_LOCAL_PROXY") == "1"
                   and request.headers.get("sec-fetch-site") == "same-origin"
                   and request.headers.get("origin") == str(request.base_url).rstrip("/"))
    _local_action(request, authenticated_proxy=local_proxy)


@router.put("/agent/automation", response_model=AgentAutomationStatus, responses={
    403: {"model": ApiError, "description": "Local administrator required."},
    409: {"model": ApiError, "description": "Automation revision changed or archive is read-only."},
})
async def update_agent_automation(
    edit: AgentAutomationPolicy, request: Request, manager: TaskManager,
) -> AgentAutomationStatus:
    _local_agent_action(request)
    try:
        return await manager.configure(edit)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None


@router.post("/agent/probe", response_model=AgentProbeResult, responses={
    403: {"model": ApiError, "description": "Local administrator required."},
    409: {"model": ApiError, "description": "Automation changed, model unavailable, busy or cooling down."},
})
async def probe_agent(edit: AgentProbeRequest, request: Request, manager: TaskManager) -> AgentProbeResult:
    """Test the selected model with synthetic archived observations, without saving a production task."""
    _local_agent_action(request)
    check = asyncio.create_task(manager.probe(edit))
    try:
        while not check.done():
            await asyncio.wait({check}, timeout=0.5)
            if not check.done() and await request.is_disconnected():
                raise HTTPException(499, "agent_probe_cancelled")
        return check.result()
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    finally:
        if not check.done():
            check.cancel()
        await asyncio.gather(check, return_exceptions=True)


@router.get("/agent/tasks/{task_id}", response_model=AgentTaskResult)
def agent_task(task_id: str, manager: TaskManager) -> AgentTaskResult:
    task = manager.get(task_id)
    if task is None:
        raise HTTPException(404, "agent_task_not_found")
    return reviewed_detail(task)


@router.post("/agent/tasks/{task_id}/cancel", response_model=AgentTaskResult,
             responses={409: {"model": ApiError, "description": "Read-only archive (agent_read_only)."}})
async def cancel_agent_task(task_id: str, manager: TaskManager) -> AgentTaskResult:
    try:
        task = await manager.cancel(task_id)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    if task is None:
        raise HTTPException(404, "agent_task_not_found")
    return task


@router.post("/agent/tasks/{task_id}/retry", status_code=202, response_model=AgentTaskResult,
             responses={403: {"model": ApiError, "description": "Administrator token required."},
                        409: {"model": ApiError, "description": "Task cannot be retried in its current state or archive is read-only."}})
async def retry_agent_task(task_id: str, request: Request, manager: TaskManager) -> AgentTaskResult:
    _require_agent_admin(request)
    try:
        task = await manager.retry(task_id)
    except ResearchConflict as error:
        raise HTTPException(409, str(error)) from None
    except AgentRetryRejected:
        raise HTTPException(409, "agent_task_not_retryable") from None
    if task is None:
        raise HTTPException(404, "agent_task_not_found")
    return task


@router.get("/agent/tasks/{task_id}/events", response_class=StreamingResponse,
            responses={404: {"model": ApiError, "description": "Unknown agent task (agent_task_not_found)."}})
async def agent_task_events(task_id: str, manager: TaskManager) -> StreamingResponse:
    if await asyncio.to_thread(manager.get, task_id) is None:
        raise HTTPException(404, "agent_task_not_found")

    async def events():
        async for state in manager.stream(task_id):
            if state is None:
                yield ": heartbeat\n\n"
            else:
                if state.status == "completed":
                    state = await asyncio.to_thread(reviewed_detail, state)
                yield f"event: {state.status}\ndata: {state.model_dump_json()}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/workspace/{answer_id}", responses={
    404: {"model": ApiError, "description": "Unknown workspace answer (workspace_answer_not_found)."},
})
def workspace_answer(answer_id: str, engine: Engine) -> WorkspaceResult:
    answer = engine.store.workspace_answer(answer_id)
    if answer is None:
        raise HTTPException(404, "workspace_answer_not_found")
    return answer


class PredictionRecord(BaseModel):
    prediction: Prediction
    evaluation: PredictionEvaluation | None
    status: PredictionStatus


def _prediction_record(
    engine: ResearchEngine, prediction: Prediction, evaluation: PredictionEvaluation | None,
    now: datetime, snapshot: Callable[[str], Overview | None],
) -> PredictionRecord:
    instrument = engine.instruments.get(prediction.instrumentId)
    status = ("evaluated" if evaluation is not None else
              pending_prediction_status(prediction, instrument.assetClass if instrument else None, now, snapshot))
    return PredictionRecord(prediction=prediction, evaluation=evaluation, status=status)


class Lab(BaseModel):
    predictions: list[PredictionRecord]
    statistics: PredictionStats
    demoStatistics: PredictionStats


@router.get("/lab")
def lab(engine: Engine) -> Lab:
    predictions, evaluations = engine.store.predictions()
    now = engine.now()
    snapshot = cache(engine.store.snapshot)
    return Lab(
        predictions=[_prediction_record(engine, item, evaluations.get(item.id), now, snapshot) for item in predictions],
        statistics=summarize_predictions([item for item in predictions if item.source != "demo"], evaluations),
        demoStatistics=summarize_predictions([item for item in predictions if item.source == "demo"], evaluations),
    )


@router.get("/lab/predictions/{prediction_id}")
def prediction_record(prediction_id: str, engine: Engine) -> PredictionRecord:
    result = engine.store.prediction(prediction_id)
    if result is None:
        raise HTTPException(404, "prediction_not_found")
    prediction, evaluation = result
    return _prediction_record(engine, prediction, evaluation, engine.now(), engine.store.snapshot)


@router.post("/lab/predictions", status_code=201)
def add_prediction(draft: PredictionDraft, engine: Engine) -> PredictionRecord:
    _instrument(engine, draft.instrumentId)
    report_id, judgment = draft.evidenceReportId, draft.judgment
    if draft.sourceClaim is not None:
        claim = _claim(engine, draft.sourceClaim)
        if report_id is not None and report_id != draft.sourceClaim.reportId:
            raise HTTPException(422, "prediction_evidence_report_mismatch")
        report_id = draft.sourceClaim.reportId
        judgment = judgment or claim.text
    elif not draft.evidenceIds:
        report_id = None
    _evidence(engine, draft.evidenceIds, report_id)
    overview = engine.overview(draft.instrumentId)
    now = engine.now()
    bar = prediction_baseline(overview, now)
    if bar is None:
        raise HTTPException(422, "prediction_baseline_unavailable")
    asset_class = overview.instrument.assetClass
    window = prediction_window(asset_class, now, draft.horizon)
    close_at = None
    if draft.executionRule == "specified_close":
        if draft.executionCloseDate is None or (close_at := prediction_close_at(asset_class, draft.executionCloseDate)) is None:
            raise HTTPException(422, "prediction_execution_close_invalid")
        if not now < close_at <= window.endAt:
            raise HTTPException(422, "prediction_execution_close_outside_window")
    elif draft.executionCloseDate is not None:
        raise HTTPException(422, "prediction_execution_close_unexpected")
    benchmark = BENCHMARK_ID if overview.instrument.assetClass == "equity" else BTC_ID if overview.instrument.quote == "USD" else None
    fields = draft.model_dump(exclude={"evidenceReportId", "judgment"})
    prediction = Prediction(**fields, evidenceReportId=report_id, judgment=judgment, id=uuid4().hex, createdAt=now,
                            baselineDate=bar.sessionDate, baselineClose=bar.close, source=overview.marketMeta.source,
                            window=window, executionCloseAt=close_at,
                            benchmarkId=benchmark if benchmark in engine.instruments and benchmark != draft.instrumentId else None)
    engine.store.add_prediction(prediction)
    return PredictionRecord(prediction=prediction, evaluation=None, status="pending")


@router.get("/lab/backtest")
def backtest(
    engine: Engine, instrument: str, horizon: Annotated[int, Query(ge=1, le=60)] = 5,
    lookback: Annotated[int, Query(ge=1, le=30)] = 3,
    fee_bps_per_side: Annotated[float, Query(alias="feeBpsPerSide", ge=0, le=10_000)] = 0,
    split_date: Annotated[date | None, Query(alias="splitDate", description="Last in-sample session, inclusive. Defaults to the first 70% of sessions.")] = None,
    point_in_time_only: Annotated[bool, Query(alias="pointInTimeOnly", description="Exclude reconstructed signals from strategy curves.")] = False,
) -> BacktestResult:
    _instrument(engine, instrument)
    snapshot = engine.store.snapshot(instrument) or engine.overview(instrument)
    return engine.store.price_replay(snapshot, horizon, lookback, fee_bps_per_side=fee_bps_per_side,
                                     split_date=split_date, point_in_time_only=point_in_time_only)


@router.get("/lab/event-study")
def historical_events(
    engine: Engine, instrument: str, q: Annotated[str, Query(max_length=120)] = "",
    horizon: Annotated[int, Query(ge=1, le=60)] = 5,
    start: Annotated[date | None, Query(description="First UTC date of event availability, inclusive")] = None,
    end: Annotated[date | None, Query(description="Last UTC date of event availability, inclusive")] = None,
) -> EventStudy:
    _instrument(engine, instrument)
    if start is not None and end is not None and start > end:
        raise HTTPException(422, "invalid_archive_date_range")
    snapshot = engine.store.snapshot(instrument) or engine.overview(instrument)
    evidence = engine.store.replay_evidence(snapshot.instrument, snapshot.marketMeta.source == "demo", q, start, end)
    return event_study(snapshot, horizon, evidence)


@router.get("/lab/macro-study")
def historical_macro(
    engine: Engine, instrument: str, series: str,
    horizon: Annotated[int, Query(ge=1, le=60)] = 5,
) -> EventStudy:
    _instrument(engine, instrument)
    if series not in MACRO_NAMES:
        raise HTTPException(404, "macro_series_not_found")
    snapshot = engine.store.snapshot(instrument) or engine.overview(instrument)
    updates = engine.store.macro_updates(series) if snapshot.marketMeta.source != "demo" else []
    return event_study(snapshot, horizon, updates, macro=True)


class _CpiRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handle = super().get_route_handler()

        async def validated(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError:
                raise HTTPException(422, "invalid_cpi_study") from None

        return validated


cpi_router = APIRouter(prefix="/lab", route_class=_CpiRoute, responses={
    422: {"model": ApiError, "description": "Invalid CPI request, range or observation cutoff (invalid_cpi_study)."},
})


def _cpi_bounds(params: CpiRange, cutoff: datetime) -> tuple[str, str]:
    try:
        return params.bounds(cutoff)
    except ValueError:
        raise HTTPException(422, "invalid_cpi_study") from None


@cpi_router.post("/cpi-sync")
def cpi_sync(engine: Engine, body: CpiRange | None = None) -> CpiSyncResult:
    params = body or CpiRange()
    start, end = _cpi_bounds(params, engine.now())
    result = engine.cpi_sync.run(manual=True, start_month=start, end_month=end if params.endMonth else None)
    return CpiSyncResult(status=result, sources=engine.cpi_sync.statuses())


@cpi_router.post("/cpi-study")
async def cpi_study(engine: Engine, body: CpiStudyRequest | None = None) -> CpiStudyResult:
    params = body or CpiStudyRequest()
    now = engine.now()
    cutoff = params.asOf or now
    if cutoff > now:
        raise HTTPException(422, "invalid_cpi_study")
    _cpi_bounds(params, cutoff)
    # A dated reconstruction reads the archive. Calendar maintenance never follows a simulated clock.
    if params.asOf is None and not engine.cpi_sync.offline:
        await run_in_threadpool(engine.cpi_sync.run)
    return await engine.cpi_replay.run(params, cutoff)


router.include_router(cpi_router)


class Portfolio(PositionLedger):
    analysis: PortfolioAnalysis
    calendar: list[CalendarRelease]
    events: list[FinancialEvent]
    freshnessCheckedAt: UtcDatetime


class PortfolioCSV(Input):
    csv: str = Field(min_length=1, max_length=65_536)


@router.get("/portfolio")
def portfolio(engine: Engine, response: Response) -> Portfolio:
    response.headers["Cache-Control"] = "no-store"
    now = engine.now()
    with engine.store.connect() as db:
        ledger, snapshots = engine.store.priced_ledger(db, BENCHMARK_ID)
    positions = ledger.positions
    analysis = analyze_portfolio(positions, snapshots, snapshots.get(BENCHMARK_ID), now=now)
    ids = {position.instrumentId for position in positions}
    thesis_ids = {position.thesisId for position in positions if position.thesisId}
    relevant = engine.store.search_events(16, instruments=ids, thesis_ids=thesis_ids).items if ids else []
    today = now.astimezone(NEW_YORK).date()
    calendar = [release for release in engine.store.source_batch().calendar
                if release.date >= today and (not release.instruments or ids.intersection(release.instruments))]
    return Portfolio(**dict(ledger), analysis=analysis, calendar=calendar[:24], events=relevant, freshnessCheckedAt=now)


@router.get("/portfolio/risk")
def portfolio_risk(
    engine: Engine, response: Response, sessions: Annotated[int, Query(ge=20, le=120)] = 60,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> RiskReview:
    response.headers["Cache-Control"] = "no-store"
    return portfolio_review(engine.store, engine.now(), sessions, days, public_store=engine.public_store)


@router.get("/portfolio/operations")
def portfolio_operations(
    engine: Engine, response: Response, before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
) -> OperationPage:
    response.headers["Cache-Control"] = "no-store"
    return engine.store.position_operations(before)


def _currency(engine: ResearchEngine, instrument_id: str) -> str:
    instrument = engine.instruments[instrument_id]
    return instrument.quote or instrument.currency


@router.post("/portfolio/trades", status_code=201)
def record_trade(trade: PositionTrade, engine: Engine) -> PositionOperation:
    """Record a local purchase or sale using moving average cost. Never places an order."""
    _instrument(engine, trade.instrumentId)
    try:
        return engine.store.record_trade(trade, _currency(engine, trade.instrumentId), engine.now())
    except PositionConflict as error:
        raise HTTPException(409, str(error)) from None


def _check_position(position: PortfolioPosition, engine: ResearchEngine) -> None:
    _instrument(engine, position.instrumentId)
    if position.thesisId:
        _thesis(engine, position.thesisId)


@router.put("/portfolio/positions")
def save_position(
    position: PortfolioPosition, engine: Engine, createOnly: bool = False,
    revision: Annotated[int | None, Query(ge=0)] = None,
) -> PortfolioPosition:
    _check_position(position, engine)
    try:
        currencies = {position.instrumentId: _currency(engine, position.instrumentId)}
        engine.store.save_positions([position], currencies, engine.now(), revision=revision, create_only=createOnly)
    except PositionConflict as error:
        raise HTTPException(409, str(error)) from None
    return position


def _position_csv(request: PortfolioCSV, engine: ResearchEngine) -> tuple[list[PortfolioPosition], dict[str, str]]:
    reader = csv.DictReader(StringIO(request.csv.lstrip("﻿")), strict=True, skipinitialspace=True)
    rows, seen = [], set()
    try:
        fields = reader.fieldnames or []
        if not {"instrumentId", "quantity"} <= set(fields) or len(fields) != len(set(fields)) or not set(fields) <= set(PortfolioPosition.model_fields):
            raise HTTPException(422, "portfolio_csv_header")
        for row in reader:
            if None in row or len(rows) >= 100:
                raise ValueError
            values = {"instrumentId": (row.get("instrumentId") or "").strip(), "quantity": float(row.get("quantity") or 0)}
            for name, convert, default in (("entryPrice", float, None), ("sector", unescape_text, "未分类"),
                                           ("leverage", float, 1), ("thesisId", str, None)):
                if (cell := row.get(name)) is not None:
                    value = cell.strip()
                    values[name] = convert(value) if value else default
            position = PortfolioPosition.model_validate(values)
            if position.instrumentId in seen:
                raise ValueError
            _check_position(position, engine)
            seen.add(position.instrumentId)
            rows.append(position)
    except (ValueError, ValidationError, csv.Error, HTTPException):
        raise HTTPException(422, f"portfolio_csv_row:{reader.line_num}") from None
    if not rows:
        raise HTTPException(422, "portfolio_csv_empty")
    return rows, {item.instrumentId: _currency(engine, item.instrumentId) for item in rows}


@router.post("/portfolio/import/preview")
def preview_positions(request: PortfolioCSV, engine: Engine, response: Response) -> PositionImportPreview:
    """Validate a local CSV against one ledger revision without modifying the portfolio."""
    response.headers["Cache-Control"] = "no-store"
    rows, currencies = _position_csv(request, engine)
    return preview_import(engine.store.position_ledger(), rows, currencies)


@router.post("/portfolio/import")
def import_positions(
    request: PortfolioCSV, engine: Engine, revision: Annotated[int | None, Query(ge=0)] = None,
) -> list[PortfolioPosition]:
    rows, currencies = _position_csv(request, engine)
    try:
        return engine.store.save_positions(rows, currencies, engine.now(), revision=revision, importing=True)
    except PositionConflict as error:
        raise HTTPException(409, str(error)) from None


@router.delete("/portfolio/positions/{instrument}", status_code=204)
def delete_position(
    instrument: str, engine: Engine, revision: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    currency = _currency(engine, instrument) if instrument in engine.instruments else None
    try:
        if not engine.store.remove_position(instrument, currency, engine.now(), revision):
            raise HTTPException(404, "position_not_found")
    except PositionConflict as error:
        raise HTTPException(409, str(error)) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
