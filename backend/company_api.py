"""Company research lives outside the public workspace and read-only MCP."""

from datetime import UTC, date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import company_agent as agent
from . import company_feeds as feeds
from . import company_financials as financials
from . import company_forecast as forecast
from . import company_memory as memory
from . import company_records as book
from . import equity_forward
from .company_quality import (
    CompanyQuality,
    QualityHistory,
    QualityScreen,
    company_quality,
    quality_history,
    upcoming_earnings,
)
from .company_study import Study, sample
from .company_valuation import ValuationInputs, valuation_inputs
from .equity_composite import Scenario
from .equity_fundamentals import Fundamentals
from .equity_studies import StudyBook, StudyRow, StudyScope, combined, study_scope
from .equity_validation import Validation
from .market import NEW_YORK
from .models import Instrument, UtcDatetime
from .quote_vendors import FEED_ERRORS
from .research import ResearchEngine
from .research_analysis import BENCHMARK_ID
from .research_api import Engine
from .research_claude_api import _local_action
from .research_earnings_archive import EarningsCalendar
from .research_models import FinancialEvent, Input, Thesis
from .research_public import _Meter, _QuotaReached
from .research_store import ArchiveFilters
from .vendor_config import demo_data_enabled


def no_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1/research/companies", tags=["Company research"], dependencies=[Depends(no_cache)])


class Update(BaseModel):
    at: UtcDatetime
    text: str
    method: Literal["rules", "claude", "local_model"]
    view: Literal["unknown", "challenge", "support"]


class CompanyChoice(BaseModel):
    instrument: Instrument
    held: bool
    tracked: bool
    update: Update | None
    due: date | None


class CompanyPage(BaseModel):
    demo: bool
    today: date
    choices: list[CompanyChoice]
    instrument: Instrument
    revision: int
    records: list[book.CompanyRecord]
    filings: list[financials.Filing]
    cik: str | None
    syncedAt: UtcDatetime | None
    events: list[FinancialEvent]
    moreEvents: bool
    earnings: EarningsCalendar
    themes: list[Thesis]
    evidence: list[book.Citation]
    context: str
    model: str | None
    peer: Instrument | None
    peerFilings: list[financials.Filing]
    peerQuality: CompanyQuality | None
    agent: agent.AgentState
    forecasts: list[forecast.RevenueComparison]
    quality: CompanyQuality
    valuationInputs: ValuationInputs


class MemoRequest(Input):
    revision: int = Field(strict=True, ge=0)
    context: str
    question: book.Short
    method: Literal["rules", "local_model"]
    model: str | None


def scope_for(engine: ResearchEngine, instrument: str) -> tuple[bool, str]:
    item = engine.instruments.get(instrument)
    if not item or not agent.eligible(item):
        raise HTTPException(404, "company_not_found")
    return demo_data_enabled(), instrument


def _choices(engine: ResearchEngine) -> list[CompanyChoice]:
    positions = [p.instrumentId for p in engine.store.positions()]
    held = set(positions)
    updates = {}
    targets = set(agent.targets(engine, held=positions))
    with engine.store.connect() as db:
        schedule = book.schedule(db, demo_data_enabled())
        if not demo_data_enabled():
            targets.update(i for i, in db.execute("SELECT instrument FROM company_job WHERE pinned=1"))
            for key, raw in db.execute("""
                SELECT instrument,data FROM company_study
                WHERE rowid IN (SELECT max(rowid) FROM company_study GROUP BY instrument)
            """):
                if key in targets:
                    study = Study.model_validate_json(raw)
                    assessment = study.assessment
                    point = next((p for p in assessment.points if p.topic == "review"), assessment.points[0])
                    updates[key] = Update(at=study.createdAt, text=point.text, method=study.method, view=assessment.view)
                    schedule[key] = min(schedule.get(key, date.max), study.reviewOn)
    choices = [CompanyChoice(instrument=i, held=i.id in held, tracked=i.id in targets,
                             update=updates.get(i.id), due=schedule.get(i.id))
               for i in engine.instruments.values() if agent.eligible(i)]
    return sorted(choices, key=lambda c: (not c.held, not c.tracked, c.due or date.max, c.instrument.symbol))


@router.get("/schedule")
def reminders(engine: Engine) -> list[CompanyChoice]:
    return [c for c in _choices(engine) if c.due]


def _load(engine: ResearchEngine, instrument: str | None, peer: str | None = None) -> CompanyPage:
    choices = _choices(engine)
    if not choices:
        raise HTTPException(404, "company_not_found")
    instrument = instrument or choices[0].instrument.id
    scope = scope_for(engine, instrument)
    demo = scope[0]
    now = engine.now().astimezone(UTC)
    with engine.store.connect() as db:
        db.execute("BEGIN")
        records = book.latest(db, scope)
        inputs = valuation_inputs(db, scope, now)
        cited = [record.id for record in records if not record.archived and isinstance(record.data, book.Rationale)]
        originals = book.first_versions(db, scope, cited[:memory.RATIONALE_LIMIT])
    cik = None if demo else financials.manual_identity(engine.sources, instrument)
    statements, synced = financials.filings(engine.store, engine.public_store, scope, now, records, cik)
    events = engine.store.search_events(100, ArchiveFilters(instrument=instrument), published_through=now)
    calendar = engine.earnings.calendar(now.date() - timedelta(days=1095), now.date() + timedelta(days=180), instrument)
    themes = [t for t in engine.store.theses() if instrument in t.instruments]
    evidence = memory.citations(records, originals, statements, events.items, calendar, themes)
    tracked = any(c.tracked for c in choices if c.instrument.id == instrument)
    status = agent.state(engine, instrument, now, tracked=tracked)
    if demo:
        status.studies = [sample([r for r in statements if r.source == "demo"],
                                 memory.citations([], {}, [], [], calendar, []), now, instrument)]
    elif status.studies:
        previous = status.studies[0]
        for point in previous.assessment.points[:6]:
            evidence.append(book.Citation(id=f"study-{previous.id}-{len(evidence)}",
                                          title="自动研究 · 待核验", detail=point.text,
                                          date=previous.createdAt.date(), url=None, source="自动研究"))
        evidence = evidence[:36]
    if (peer is None and (candidate := agent.suggested_peer(instrument, status.studies))
            and candidate.id in engine.instruments):
        peer = candidate.id
    peer_statements = []
    if peer:
        if instrument == peer:
            raise HTTPException(422, "company_self_link")
        peer_scope = scope_for(engine, peer)
        with engine.store.connect() as db:
            other = book.latest(db, peer_scope)
        peer_statements, _ = financials.filings(engine.store, engine.public_store, peer_scope, now, other,
                                               None if demo else financials.manual_identity(engine.sources, peer))
    targets = forecast.comparisons(engine.store, scope, statements, now.date())
    return CompanyPage(agent=status, forecasts=targets, demo=demo, today=now.date(), choices=choices,
                       instrument=engine.instruments[instrument], valuationInputs=inputs,
                       revision=records[0].revision if records else 0, records=records, filings=statements,
                       cik=cik, syncedAt=synced, events=events.items, moreEvents=events.next is not None,
                       earnings=calendar, themes=themes, evidence=evidence, context=memory.context_id(evidence),
                       model=engine.local_model.name if engine.local_model and not demo else None,
                       peer=engine.instruments.get(peer), peerFilings=peer_statements,
                       peerQuality=company_quality(peer, peer_statements, now, demo) if peer else None,
                       quality=company_quality(instrument, statements, now, demo,
                                               upcoming_earnings(calendar, now, demo).get(instrument)))


@router.get("")
def company_page(engine: Engine, instrument: str | None = None, peer: str | None = None) -> CompanyPage:
    return _load(engine, instrument, peer)


@router.get("/quality", summary="Screen the local company list without requesting new filings or market data")
def quality_screen(engine: Engine) -> QualityScreen:
    now = engine.now().astimezone(UTC)
    today = now.astimezone(NEW_YORK).date()
    demo = demo_data_enabled()
    ciks = {key: None if demo else financials.manual_identity(engine.sources, key)
            for key, item in engine.instruments.items() if agent.eligible(item)}
    calendar = engine.earnings.calendar(today, today + timedelta(days=30))
    dates = upcoming_earnings(calendar, now, demo)
    rows = engine.quality_index.read(engine.store, engine.public_store, ciks, now, demo, dates)
    read_only = engine.store.read_only or engine.public_store.read_only
    return QualityScreen(demo=demo, readOnly=read_only, checkedAt=now, rows=rows,
                         secSyncIds=[] if read_only else [key for key, cik in ciks.items() if cik])


def _prices_enabled(engine: ResearchEngine) -> bool:
    return (not demo_data_enabled() and not engine.store.read_only and not engine.public_store.read_only
            and BENCHMARK_ID in engine.instruments and "yfinance" in feeds._allowed(engine)[0])


def _studies(engine: ResearchEngine, keys: list[str], horizon: int):
    if horizon not in (5, 20, 60):
        raise HTTPException(422, "equity_horizon")
    demo = demo_data_enabled()
    ciks = {key: None if demo else financials.manual_identity(engine.sources, key) for key in keys}
    sync = [] if engine.store.read_only or engine.public_store.read_only else [k for k, cik in ciks.items() if cik]
    scope = study_scope(demo, engine.now(), horizon, _prices_enabled(engine), sync,
                        engine.store.read_only or engine.public_store.read_only,
                        replay=engine.study_index.replay if engine.store.read_only else None)
    return scope, engine.study_index.read(engine.store, ciks, scope)


@router.get("/judgments", summary="Compare local close-based composite calls, without upstream requests")
def judgment_screen(engine: Engine, horizon: int = 20) -> StudyBook:
    keys = [key for key, item in engine.instruments.items() if agent.eligible(item)]
    scope, results = _studies(engine, keys, horizon)
    return StudyBook(**dict(scope), rows=[r.row for r in results], accuracy=combined(results, False),
                     recent=combined(results, True))


class StudyPage(StudyScope):
    row: StudyRow
    validation: Validation | None
    filings: dict[date, Fundamentals]
    forward: equity_forward.ForwardReview | None
    scenarios: list[Scenario]


@router.get("/{instrument}/judgment", summary="Inspect the same four inputs on current and historical closes")
def judgment(engine: Engine, instrument: str, horizon: int = 20, brief: bool = False) -> StudyPage:
    scope_for(engine, instrument)
    scope, (result,) = _studies(engine, [instrument], horizon)
    return StudyPage(**dict(scope), row=result.row, validation=None if brief else result.validation,
                     filings={} if brief else result.filings,
                     scenarios=[] if brief else result.scenarios,
                     forward=None if brief else equity_forward.review(engine.store, scope, result.row))


@router.post("/{instrument}/judgment/forward", dependencies=[Depends(_local_action)], status_code=201,
             summary="Freeze the displayed composite call once before the next session opens")
def record_judgment(engine: Engine, instrument: str, edit: equity_forward.RecordCall) -> equity_forward.ForwardReview:
    scope_for(engine, instrument)
    scope, (result,) = _studies(engine, [instrument], edit.horizon)
    try:
        equity_forward.record(engine.store, scope, result.row, edit, engine.now)
    except ValueError as exc:
        code = str(exc)
        if code not in ("equity_record_disabled", "equity_record_closed", "equity_already_recorded", "equity_study_changed"):
            raise
        raise HTTPException(403 if code == "equity_record_disabled" else 409, code) from None
    scope.checkedAt = engine.now().astimezone(UTC)
    return equity_forward.review(engine.store, scope, result.row)


@router.post("/{instrument}/judgment/prices", dependencies=[Depends(_local_action)],
             summary="Update long, split-adjusted daily histories for the selected stock and SPY")
def judgment_prices(engine: Engine, instrument: str) -> dict[str, bool]:
    scope_for(engine, instrument)
    if not _prices_enabled(engine):
        raise HTTPException(403, "equity_history_disabled")
    now = engine.now().astimezone(UTC)

    def debit():
        _Meter(engine.public_store, "company:yahoo", now, single_document=True).before_request(None)

    try:
        items = [engine.instruments[key] for key in (instrument, BENCHMARK_ID)]
        return engine.study_index.refresh_prices(engine.store, items, now, debit)
    except _QuotaReached:
        raise HTTPException(429, "equity_history_quota") from None
    except (*FEED_ERRORS, IndexError, RuntimeError):
        raise HTTPException(503, "equity_history_unavailable") from None


@router.get("/{instrument}/quality", summary="Compare the most recent financial statements without running research")
def quality(engine: Engine, instrument: str) -> CompanyQuality:
    scope = scope_for(engine, instrument)
    now = engine.now().astimezone(UTC)
    demo, _ = scope
    today = now.astimezone(NEW_YORK).date()
    cik = None if demo else financials.manual_identity(engine.sources, instrument)
    rows = financials.screen_filings(engine.store, engine.public_store, {instrument: cik}, now, demo)
    calendar = engine.earnings.calendar(today, today + timedelta(days=30), instrument)
    return company_quality(instrument, rows[instrument], now, demo, upcoming_earnings(calendar, now, demo).get(instrument))


@router.get("/{instrument}/quality/history", summary="Audit up to eight locally archived periods from one source")
def history_quality(engine: Engine, instrument: str, source: financials.FilingSource | None = None) -> QualityHistory:
    demo, _ = scope_for(engine, instrument)
    now = engine.now().astimezone(UTC)
    cik = None if demo else financials.manual_identity(engine.sources, instrument)
    rows = financials.screen_filings(engine.store, engine.public_store, {instrument: cik}, now, demo, history=True)
    return quality_history(instrument, rows[instrument], now, demo, source)


@router.put("/automation", dependencies=[Depends(_local_action)], status_code=204)
def automation(engine: Engine, change: agent.Settings) -> Response:
    if not agent.enabled(engine):
        raise HTTPException(403, "company_offline")
    try:
        agent.configure(engine, change)
    except ValueError:
        raise HTTPException(409, "company_changed") from None
    return Response(status_code=204)


class Follow(Input):
    pinned: bool = Field(strict=True)


@router.put("/{instrument}/follow", dependencies=[Depends(_local_action)], status_code=204)
def follow(engine: Engine, instrument: str, change: Follow) -> Response:
    scope_for(engine, instrument)
    if not agent.enabled(engine):
        raise HTTPException(403, "company_offline")
    agent.pin(engine, instrument, change.pinned)
    return Response(status_code=204)


@router.get("/{instrument}/study/{study_id}")
def saved_study(engine: Engine, instrument: str, study_id: str) -> Study:
    demo, _ = scope_for(engine, instrument)
    if not demo:
        with engine.store.connect() as db:
            row = db.execute("SELECT data FROM company_study WHERE instrument=? AND id=?", (instrument, study_id)).fetchone()
            if row:
                return Study.model_validate_json(row[0])
    raise HTTPException(404, "company_study_missing")


@router.get("/{instrument}/records/{record_id}")
def versions(engine: Engine, instrument: str, record_id: str) -> list[book.CompanyRecord]:
    scope = scope_for(engine, instrument)
    with engine.store.connect() as db:
        rows = [book.CompanyRecord.model_validate_json(data) for data, in db.execute(
            "SELECT data FROM company_record WHERE demo=? AND instrument=? AND id=? ORDER BY revision DESC",
            (*scope, record_id))]
    if not rows:
        raise HTTPException(404, "company_record_missing")
    return rows


def _write(engine: ResearchEngine, instrument: str, revision: int, **kwargs) -> book.CompanyRecord:
    scope = scope_for(engine, instrument)
    if engine.store.read_only:
        raise HTTPException(403, "company_read_only")
    try:
        with engine.store.connect() as db:
            return book.save(db, scope, engine.now().astimezone(UTC), revision, **kwargs)
    except book.RecordConflict as error:
        raise HTTPException(409, str(error)) from None


def _checked(engine: ResearchEngine, instrument: str, revision: int, context: str | None) -> CompanyPage:
    page = _load(engine, instrument)
    if revision != page.revision or context != page.context:
        raise HTTPException(409, "company_changed")
    return page


@router.post("/{instrument}/records", status_code=201)
def record(engine: Engine, instrument: str, edit: book.RecordChange) -> book.CompanyRecord:
    scope_for(engine, instrument)
    data = edit.data
    today = engine.now().astimezone(UTC).date()
    if isinstance(data, book.ConnectionNote):
        if data.target == instrument:
            raise HTTPException(422, "company_self_link")
        scope_for(engine, data.target)
    if any(getattr(data, key, today) > today for key in ("issued", "day", "asOf", "filed")):
        raise HTTPException(422, "company_future_record")
    evidence = None
    if isinstance(data, book.Review):
        if data.due <= today:
            raise HTTPException(422, "company_review_due")
        evidence = _checked(engine, instrument, edit.revision, edit.context).evidence
    return _write(engine, instrument, edit.revision, data=data, record_id=edit.id, evidence=evidence)


@router.post("/{instrument}/records/{record_id}/archive")
def archive(engine: Engine, instrument: str, record_id: str, revision: Annotated[int, Query(ge=0)]) -> book.CompanyRecord:
    return _write(engine, instrument, revision, record_id=record_id)


@router.post("/{instrument}/sync", dependencies=[Depends(_local_action)])
def sync_statements(engine: Engine, instrument: str) -> dict[str, int]:
    demo, _ = scope_for(engine, instrument)
    if demo or engine.store.read_only or engine.public_store.read_only:
        raise HTTPException(403, "company_offline")
    now = engine.now().astimezone(UTC)
    meter = _Meter(engine.public_store, "sec:company", now, single_document=True)
    try:
        return {"added": financials.sync(engine.store, engine.sources, instrument, now, meter=meter, manual=True)}
    except _QuotaReached:
        raise HTTPException(429, "company_sec_quota") from None
    except ValueError as error:
        code = str(error)
        statuses = {"company_sync_wait": 429, "company_sec_config": 422, "company_sec_empty": 422}
        raise HTTPException(statuses.get(code, 503), code if code in statuses else "company_sec_unavailable") from None


@router.post("/{instrument}/memory", status_code=201)
async def remember(engine: Engine, instrument: str, request: MemoRequest, http: Request) -> book.CompanyRecord:
    if request.method == "local_model":
        _local_action(http)
    page = await run_in_threadpool(_checked, engine, instrument, request.revision, request.context)
    if not page.evidence or engine.store.read_only:
        raise HTTPException(422, "company_no_evidence")
    if request.method == "local_model":
        if not page.model or page.model != request.model:
            raise HTTPException(409, "company_model_changed")
        result, diagnostic = await engine._synthesize(
            memory.model_inputs(page.evidence),
            f"仅分析 {instrument} 的长期经营变化。区分个人判断、历史研判与原始事实，核对最初判断及反证，"
            f"逐项引用，指出缺口与下次核验事项，不提供交易指令。问题：{request.question}",
        )
        if not result:
            raise HTTPException(503, "company_model_" + diagnostic.status)
        reading = result.reading
        claims = reading.summary + reading.risks + reading.nextChecks + reading.pendingJudgments
        ids = {c.id for c in page.evidence}
        if not claims or any(not set(claim.evidenceIds) <= ids for claim in claims):
            raise HTTPException(503, "company_model_invalid_citations")
    else:
        reading = memory.digest(page.evidence)
    memo = book.Memo(kind="memo", method=request.method, model=page.model if request.method == "local_model" else None,
                     question=request.question, reading=reading)
    return await run_in_threadpool(_write, engine, instrument, request.revision, data=memo, evidence=page.evidence)
