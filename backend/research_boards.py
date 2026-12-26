"""Read-only projections of saved research for the daily summary and the watchlist."""

from datetime import UTC, date, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, FiniteFloat

from .equity_opinions import OpinionAnchor
from .market import NEW_YORK, equity_calendar
from .models import SnapshotId, UtcDatetime
from .research_alerts import AlertRule, active_alerts
from .research_analysis import BENCHMARK_ID
from .research_api import Engine
from .research_earnings_archive import EarningsCalendar
from .research_metrics import PortfolioAnalysis, analyze_portfolio, trailing_completed_closes
from .research_models import Claim, EvidenceItem, FinancialEvent, Input, Nature, ResearchPeriod
from .research_screener import ResearchScreener, build_screener
from .research_sources import CalendarRelease
from .vendor_config import demo_data_enabled


router = APIRouter(prefix="/api/v1/research", tags=["Research boards"])


class _Opinion(Input):
    demo: bool = Field(strict=True)
    revision: int = Field(ge=0, strict=True)
    direction: Literal["bullish", "bearish"] | None
    note: str | None = Field(default=None, min_length=1, max_length=400)


class OpinionEdit(_Opinion):
    snapshotId: SnapshotId | None = None


class EquityOpinion(_Opinion):
    anchor: OpinionAnchor | None = None
    instrumentId: str
    recordedAt: UtcDatetime


class OpinionBook(BaseModel):
    demo: bool
    readOnly: bool
    entries: list[EquityOpinion]


def _check_equity(engine: Engine, instrument: str) -> None:
    item = engine.instruments.get(instrument)
    if item is None:
        raise HTTPException(404, "instrument_not_found")
    if item.assetClass != "equity":
        raise HTTPException(422, "opinion_equity_required")


@router.get("/equity-opinions", summary="Latest personal views, or the last 20 revisions for one equity")
def opinions(engine: Engine, response: Response, instrument: str | None = None) -> OpinionBook:
    response.headers["Cache-Control"] = "no-store"
    demo = demo_data_enabled()
    if instrument is not None:
        _check_equity(engine, instrument)
    with engine.store.connect() as db:
        if engine.store.read_only and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='equity_opinion'"
        ).fetchone():
            return OpinionBook(demo=demo, readOnly=True, entries=[])
        if instrument is not None:
            rows = db.execute("""
                SELECT data FROM equity_opinion WHERE demo=? AND instrument=? ORDER BY revision DESC LIMIT 20
            """, (demo, instrument))
        else:
            rows = db.execute("""
                SELECT json_set(o.data, '$.note', NULL, '$.anchor', NULL) FROM equity_opinion o JOIN (
                    SELECT demo, instrument, max(revision) AS revision FROM equity_opinion
                    WHERE demo=? GROUP BY demo, instrument
                ) latest USING (demo, instrument, revision) ORDER BY instrument
            """, (demo,))
        entries = [EquityOpinion.model_validate_json(raw) for raw, in rows]
    return OpinionBook(demo=demo, readOnly=engine.store.read_only, entries=entries)


@router.put("/equity-opinions/{instrument}", summary="Version a private equity view without changing any report")
def edit_opinion(instrument: str, edit: OpinionEdit, engine: Engine, response: Response) -> EquityOpinion:
    response.headers["Cache-Control"] = "no-store"
    _check_equity(engine, instrument)
    if engine.store.read_only:
        raise HTTPException(403, "opinion_read_only")
    if edit.demo != demo_data_enabled():
        raise HTTPException(409, "opinion_mode_changed")
    if edit.direction is None and (edit.note is not None or edit.snapshotId is not None):
        raise HTTPException(422, "opinion_direction_required")
    with engine.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        revision, = db.execute("SELECT coalesce(max(revision),0) FROM equity_opinion WHERE demo=? AND instrument=?",
                               (edit.demo, instrument)).fetchone()
        if revision != edit.revision:
            raise HTTPException(409, "opinion_changed")
        now = engine.now()
        anchor = None
        if edit.snapshotId:
            anchor = engine.opinion_references.resolve(instrument, edit.snapshotId, edit.demo, now)
            if not anchor or anchor.currency != engine.instruments[instrument].currency:
                raise HTTPException(409, "opinion_snapshot_changed")
        entry = EquityOpinion(instrumentId=instrument, recordedAt=now, revision=revision + 1,
                              demo=edit.demo, direction=edit.direction, note=edit.note, anchor=anchor)
        db.execute("INSERT INTO equity_opinion VALUES (?,?,?,?)",
                   (edit.demo, instrument, entry.revision, entry.model_dump_json()))
    return entry


class BoardEvent(BaseModel):
    id: str
    title: str
    publishedAt: UtcDatetime
    nature: Nature
    demo: bool


class WatchBoard(ResearchScreener):
    unknownInstruments: list[str]
    latestEvents: dict[str, BoardEvent]
    conditions: list[AlertRule]
    removable: list[str]


@router.get("/watchlist")
def watch_board(engine: Engine) -> WatchBoard:
    watched = engine._watched_assets()
    report = engine.store.latest()
    snapshots = engine.store.snapshots(report.id, for_screen=True) if report else {}
    screen = build_screener(report, snapshots, engine.instruments, watched, engine.now())
    selected = set(watched)
    screen.rows = [row for row in screen.rows if row.instrumentId in selected]
    events = engine.store.latest_watch_events(watched)
    return WatchBoard(
        **dict(screen),
        unknownInstruments=[asset for asset in watched if asset not in engine.instruments],
        latestEvents={asset: BoardEvent(
            id=event.id, title=event.title, nature=event.nature, publishedAt=event.publishedAt,
            demo=any(item.source == "demo" for item in event.evidence),
        ) for asset, event in events.items()},
        conditions=[rule for rule in active_alerts(engine.store) if rule.instrumentId in selected
                    and (rule.kind != "quote" or engine.quote_alerts.enabled)],
        removable=[asset for asset in watched if asset not in engine.assets],
    )


@router.delete("/settings/watchlist/{instrument_id}", status_code=204)
def unfollow_instrument(instrument_id: str, engine: Engine) -> Response:
    if instrument_id in engine.assets:
        raise HTTPException(409, "base_instrument_required")
    if not engine.store.unfollow_instrument(instrument_id):
        raise HTTPException(404, "watchlist_instrument_not_found")
    return Response(status_code=204)


class OvernightMove(BaseModel):
    instrumentId: str
    symbol: str
    kind: Literal["opening_gap", "utc_day"]
    sessionDate: date
    previousDate: date
    previousClose: FiniteFloat
    price: FiniteFloat
    changePct: FiniteFloat
    source: str
    stale: bool
    currency: str
    evidenceId: str | None


class DailyDigest(BaseModel):
    marketDate: date
    checkedAt: UtcDatetime
    reportId: str | None
    reportCreatedAt: UtcDatetime | None
    reportPeriod: ResearchPeriod | None
    reportDemo: bool
    headline: str | None
    statusLabel: str | None
    overnightFrom: UtcDatetime
    overnightThrough: UtcDatetime
    moves: list[OvernightMove]
    events: list[FinancialEvent]
    hasMoreEvents: bool
    unavailable: list[str]
    positions: PortfolioAnalysis
    earnings: EarningsCalendar
    upcomingMacro: list[CalendarRelease]
    pendingJudgments: list[Claim]
    risks: list[Claim]
    nextChecks: list[Claim]
    evidence: list[EvidenceItem]


@router.get("/daily")
def daily_digest(engine: Engine) -> DailyDigest:
    now = engine.now().astimezone(UTC)
    today = now.astimezone(NEW_YORK).date()
    calendar = equity_calendar(today.year)
    prior = calendar.date_to_session((today - timedelta(days=1)).isoformat(), direction="previous")
    start = calendar.session_close(prior).to_pydatetime()
    end = min(now, calendar.session_open(calendar.next_session(prior)).to_pydatetime())
    store = engine.store
    report = store.latest()
    snapshots = store.snapshots(report.id, for_screen=True) if report else {}
    watched = engine._watched_assets()
    with store.connect() as db:
        ledger, prices = store.priced_ledger(db, BENCHMARK_ID)
    holdings = ledger.positions
    portfolio_assets = {row.instrumentId for row in holdings}
    selected = set(watched) | portfolio_assets
    screen = build_screener(report, snapshots, engine.instruments, [*watched, *sorted(portfolio_assets)], now)
    moves = []
    unavailable = sorted(selected.difference(row.instrumentId for row in screen.rows))
    for row in screen.rows:
        if row.instrumentId not in selected:
            continue
        snapshot = snapshots.get(row.instrumentId)
        bars = trailing_completed_closes(snapshot, min(report.createdAt, now), 2) if snapshot and report else []
        if len(bars) < 2 or (row.assetClass == "equity" and not bars[-1].low <= bars[-1].open <= bars[-1].high):
            unavailable.append(row.instrumentId)
            continue
        previous, latest = bars
        equity = row.assetClass == "equity"
        price = latest.open if equity else latest.close
        moves.append(OvernightMove(
            instrumentId=row.instrumentId, symbol=row.symbol, kind="opening_gap" if equity else "utc_day",
            sessionDate=latest.sessionDate, previousDate=previous.sessionDate, previousClose=previous.close, price=price,
            changePct=(price / previous.close - 1) * 100, source=snapshot.marketMeta.source, stale=row.status != "fresh",
            currency=row.currency, evidenceId=row.evidenceId,
        ))
    moves.sort(key=lambda item: -abs(item.changePct))
    # The portfolio can contain positions added after this report. Match the portfolio view's fallback behavior.
    positions = analyze_portfolio(holdings, prices, prices.get(BENCHMARK_ID), now=now)
    overnight = store.search_events(12, published_after=start, published_through=end)
    upcoming = [item for item in (report.calendar if report else ())
                if not item.instruments and (item.scheduledAt > now if item.scheduledAt else item.date >= today)]
    upcoming.sort(key=lambda item: (item.date, item.scheduledAt is None, item.scheduledAt, item.title))
    return DailyDigest(
        marketDate=today, checkedAt=now, reportId=report.id if report else None,
        reportPeriod=report.period if report else None, statusLabel=report.statusLabel if report else None,
        reportDemo=bool(report and any(item.source == "demo" for item in report.evidence)),
        reportCreatedAt=report.createdAt if report else None, headline=report.reading.headline if report else None,
        overnightFrom=start, overnightThrough=end, moves=moves, unavailable=unavailable,
        events=overnight.items, hasMoreEvents=overnight.next is not None,
        positions=positions, earnings=engine.earnings.calendar(today, today),
        upcomingMacro=upcoming[:3],
        pendingJudgments=report.reading.pendingJudgments if report else [],
        risks=report.reading.risks if report else [],
        nextChecks=report.reading.nextChecks if report else [], evidence=report.evidence if report else [],
    )
