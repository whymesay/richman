"""Read-only diagnostics from completed archived bars and user-recorded trades."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from itertools import pairwise
from math import expm1, fsum, log, prod, sqrt
from sqlite3 import Connection, DatabaseError
from statistics import covariance, variance
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat

from .demo import DEMO_SOURCE
from .market import current_price_session
from .models import DailyBar, Overview, UtcDatetime
from .research_fomc import PolicyDecision, statement_url
from .research_macro_events import Release
from .research_metrics import PortfolioPosition, prediction_close_at, trailing_completed_closes
from .research_positions import PositionOperation
from .research_public import FeedState, RealYieldDay, decision_key, snapshot_feed
from .research_rate_factors import RateCheckpoint, RateFactors, rate_checkpoints, rate_factors
from .research_real_rates import paired_history
from .research_rates import RateExposure, TreasuryDay, rate_exposure
from .research_store import ResearchStore


def chaikin_flow(bars: list[DailyBar], periods: int) -> float | None:
    """Volume-weighted close location on an already contiguous window."""
    window = bars[-periods:]
    if len(window) < periods or any(bar.volume is None for bar in window):
        return None
    scale = max(bar.volume for bar in window)
    if not scale:
        return None
    weights = [bar.volume / scale for bar in window]
    locations = [
        ((bar.close - bar.low) - (bar.high - bar.close)) / (bar.high - bar.low)
        if bar.high > bar.low else 0.0 for bar in window
    ]
    return fsum(weight * location for weight, location in zip(weights, locations)) / fsum(weights)


class RiskMember(BaseModel):
    instrumentId: str
    source: str
    snapshotId: str
    priceDate: date
    windowStart: date
    availableSessions: int = Field(ge=0)
    stale: bool
    weightPct: FiniteFloat | None = None
    contributionPct: FiniteFloat | None = None
    volatilityPct: FiniteFloat | None = None
    cmf20: FiniteFloat | None
    weakDayContributionPp: FiniteFloat | None = None
    dailyReturnsPct: list[FiniteFloat] | None = None


class RiskDay(BaseModel):
    sessionDate: date
    changePct: FiniteFloat | None
    drawdownPct: FiniteFloat
    weakDay: bool


class _EventReturn(BaseModel):
    baseDate: date
    dayZero: date
    returnD0Pct: FiniteFloat
    returnD5Pct: FiniteFloat | None
    largestMover: str
    contributionPp: FiniteFloat


class CpiReaction(_EventReturn):
    referenceMonth: str
    releasedAt: UtcDatetime
    sourceUrl: str | None


class FomcReaction(_EventReturn):
    sourceUrl: str
    dayFive: date | None
    decision: PolicyDecision | None = None
    afterD0Pct: FiniteFloat | None
    twoYearD0Bp: FiniteFloat | None
    twoYearD5Bp: FiniteFloat | None
    tenYearD0Bp: FiniteFloat | None
    tenYearD5Bp: FiniteFloat | None


class RiskGroup(BaseModel):
    assetClass: Literal["equity", "crypto"]
    currency: str
    demo: bool
    members: list[RiskMember]
    alignedSessions: int = Field(default=0, ge=0)
    cpiReactions: list[CpiReaction]
    fomcReactions: list[FomcReaction] = Field(default_factory=list)
    rateExposure: RateExposure | None = None
    rateFactors: RateFactors | None = None
    rateCheckpoints: list[RateCheckpoint] = Field(default_factory=list)
    issue: Literal["dates_mismatch", "short_history"] | None = None
    start: date | None = None
    end: date | None = None
    marketValue: FiniteFloat | None = None
    volatilityPct: FiniteFloat | None = None
    maxDrawdownPct: FiniteFloat | None = None
    worstDay: date | None = None
    worstReturnPct: FiniteFloat | None = None
    peakDate: date | None = None
    troughDate: date | None = None
    recoveryDate: date | None = None
    weakDayMeanPct: FiniteFloat | None = None
    path: list[RiskDay] | None = None


class TradeFlow(BaseModel):
    currency: str
    instrumentId: str
    trades: int
    bought: FiniteFloat
    sold: FiniteFloat
    fees: FiniteFloat
    netInvested: FiniteFloat


class RiskSource(BaseModel):
    source: Literal["treasury", "tips", "fomc"]
    state: FeedState
    fetchedAt: UtcDatetime | None = None
    through: date | None = None
    observations: int = 0


class RiskReview(BaseModel):
    publicSources: list[RiskSource]
    asOf: UtcDatetime
    revision: int
    sessions: int
    groups: list[RiskGroup]
    missing: list[str]
    leveraged: list[str]
    flowSince: UtcDatetime
    flows: list[TradeFlow]


def _trade_flows(db: Connection, since: datetime, now: datetime) -> list[TradeFlow]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'portfolio_operation'").fetchone():
        return []
    # Count partial sales and closed positions, including records beyond the ledger's first page.
    records = db.execute("""
        SELECT data FROM portfolio_operation
        WHERE json_extract(data, '$.kind') IN ('buy', 'sell')
          AND substr(json_extract(data, '$.recordedAt'), 1, 10) BETWEEN ? AND ?
    """, (since.date().isoformat(), now.date().isoformat()))
    totals = defaultdict(lambda: [0, Decimal(0), Decimal(0), Decimal(0)])
    with localcontext() as context:
        context.prec = 60
        for (data,) in records:
            trade = PositionOperation.model_validate_json(data)
            if not since <= trade.recordedAt <= now:
                continue
            row = totals[trade.currency, trade.instrumentId]
            row[0] += 1
            row[1 if trade.kind == "buy" else 2] += Decimal(str(trade.quantity)) * Decimal(str(trade.price))
            row[3] += Decimal(str(trade.fee))
        return [
            TradeFlow(currency=currency, instrumentId=key, trades=count, bought=buy, sold=sell,
                      fees=fees, netInvested=buy - sell + fees)
            for (currency, key), (count, buy, sell, fees) in sorted(totals.items())
        ]


def _event_return(group: RiskGroup, day: int, dates: list[date], weights: list[float],
                  returns: list[list[float]], portfolio: list[float]) -> dict:
    impacts = [weight * series[day] for weight, series in zip(weights, returns)]
    largest = max(range(len(impacts)), key=lambda i: abs(impacts[i]))
    path = portfolio[day:day + 6]
    return dict(
        baseDate=dates[day], dayZero=dates[day + 1], returnD0Pct=portfolio[day] * 100,
        returnD5Pct=(prod(1 + r for r in path) - 1) * 100 if len(path) == 6 else None,
        largestMover=group.members[largest].instrumentId, contributionPp=impacts[largest] * 100,
    )


def _fomc_reactions(group: RiskGroup, meetings: list[date], rates: list[TreasuryDay] | None,
                    dates: list[date], weights: list[float], returns: list[list[float]],
                    portfolio: list[float]) -> list[FomcReaction]:
    yields = {r.sessionDate: r for r in rates or []}

    def move(start, end, field):
        if start in yields and end in yields:
            return round((getattr(yields[end], field) - getattr(yields[start], field)) * 100, 6)
        return None

    results = []
    for day, statement in enumerate(dates[1:]):
        if statement not in meetings:
            continue
        through = dates[day + 6] if day + 6 < len(dates) else None
        results.append(FomcReaction(
            **_event_return(group, day, dates, weights, returns, portfolio),
            sourceUrl=statement_url(statement), dayFive=through,
            afterD0Pct=(prod(1 + r for r in portfolio[day + 1:day + 6]) - 1) * 100 if through else None,
            twoYearD0Bp=move(dates[day], statement, "twoYearPct"),
            twoYearD5Bp=move(dates[day], through, "twoYearPct"),
            tenYearD0Bp=move(dates[day], statement, "tenYearPct"),
            tenYearD5Bp=move(dates[day], through, "tenYearPct"),
        ))
    return results[::-1]


def _reactions(
    group: RiskGroup, releases: list[Release], dates: list[date], weights: list[float],
    returns: list[list[float]], portfolio: list[float],
) -> list[CpiReaction]:
    # A synthetic calendar stays separate from the real archive, including in mixed portfolios.
    events = [(r.reference_month, r.released_at, r.source_url) for r in releases
              if r.status == "released" and r.time_precision == "instant" and r.released_at]
    if group.demo:
        events = [("2026-10", datetime(2026, 11, 12, 13, 30, tzinfo=UTC), None)]
    closes = [prediction_close_at(group.assetClass, day) for day in dates]
    results = []
    for month, instant, url in sorted(events, key=lambda row: row[1], reverse=True):
        # Each interval runs from the last close at/before release to the first one after.
        day = next((i for i, (a, b) in enumerate(pairwise(closes)) if a <= instant < b), None)
        if day is None:
            continue
        results.append(CpiReaction(
            referenceMonth=month, releasedAt=instant, sourceUrl=url,
            **_event_return(group, day, dates, weights, returns, portfolio),
        ))
    return results


def _attribute(group: RiskGroup, histories: list[list[DailyBar]], values: list[float], sessions: int,
               releases: list[Release], rates: list[TreasuryDay] | None, meetings: list[date],
               tips: list[RealYieldDay] | None) -> None:
    if len({member.priceDate for member in group.members}) != 1:
        group.issue = "dates_mismatch"
        return
    group.end = group.members[0].priceDate
    # Count contiguous returns, not bars. Never roll a fresher holding back
    # to a different valuation date just to make a longer sample possible.
    for offset, rows in enumerate(zip(*(reversed(history) for history in histories))):
        if len({bar.sessionDate for bar in rows}) != 1:
            break
        group.alignedSessions = offset
    group.marketValue = fsum(values)
    weights = [value / group.marketValue for value in values]
    for member, weight in zip(group.members, weights):
        member.weightPct = weight * 100
    if any(len(bars) < sessions + 1 for bars in histories):
        group.issue = "short_history"
        return
    dates = [bar.sessionDate for bar in histories[0]]
    if any([bar.sessionDate for bar in bars] != dates for bars in histories[1:]):
        group.issue = "dates_mismatch"
        return
    group.start = dates[0]
    # Daily rebalancing to today's market weights. Covariance with the weighted
    # portfolio gives Euler contributions in linear space without an N² matrix.
    returns = [[(b.close - a.close) / a.close for a, b in pairwise(bars)] for bars in histories]
    portfolio = [fsum(w * r for w, r in zip(weights, daily)) for daily in zip(*returns)]
    group.cpiReactions = _reactions(group, releases, dates, weights, returns, portfolio)
    if not group.demo and group.assetClass == "equity" and group.currency == "USD":
        if rates:
            group.rateExposure = rate_exposure(rates, dates, portfolio)
            if tips:
                pairs = paired_history(rates, tips)
                group.rateFactors = rate_factors(pairs, dates, portfolio)
                group.rateCheckpoints = rate_checkpoints(pairs, dates, portfolio)
        if meetings:
            group.fomcReactions = _fomc_reactions(group, meetings, rates, dates, weights, returns, portfolio)
    annual = 252 if group.assetClass == "equity" else 365
    var = variance(portfolio)
    group.volatilityPct = sqrt(var * annual) * 100
    for member, weight, series in zip(group.members, weights, returns):
        member.dailyReturnsPct = [r * 100 for r in series]
        member.volatilityPct = sqrt(variance(series) * annual) * 100
        if var > 1e-30:
            member.contributionPct = weight * covariance(series, portfolio) / var * 100
    # A descriptive subset, not a forecast. Resolve ties by earlier session date.
    ranked = sorted(range(sessions), key=portfolio.__getitem__)
    weakest = ranked[:(sessions + 19) // 20]
    group.weakDayMeanPct = fsum(portfolio[i] for i in weakest) * 100 / len(weakest)
    for member, weight, series in zip(group.members, weights, returns):
        member.weakDayContributionPp = weight * fsum(series[i] for i in weakest) * 100 / len(weakest)
    worst = ranked[0]
    group.worstDay = dates[worst + 1]
    group.worstReturnPct = portfolio[worst] * 100
    # Track the peak in log space, including the initial notional before day one.
    peak = level = drawdown = 0.0
    high_date = dates[0]
    group.path = [RiskDay(sessionDate=high_date, changePct=None, drawdownPct=0, weakDay=False)]
    for day in range(1, len(dates)):
        gross = fsum(w * bars[day].close / bars[day - 1].close for w, bars in zip(weights, histories))
        level += log(gross)
        if level >= peak - 1e-14:
            peak = level
            high_date = dates[day]
            if group.troughDate and not group.recoveryDate:
                group.recoveryDate = high_date
        if level - peak < drawdown:
            drawdown = level - peak
            group.peakDate, group.troughDate, group.recoveryDate = high_date, dates[day], None
        group.path.append(RiskDay(sessionDate=dates[day], changePct=portfolio[day - 1] * 100,
                                  drawdownPct=expm1(level - peak) * 100, weakDay=day - 1 in weakest))
    group.maxDrawdownPct = expm1(drawdown) * 100


def risk_groups(positions: list[PortfolioPosition], snapshots: dict[str, Overview], now: datetime,
                sessions: int, releases: list[Release] | None = None,
                rates: list[TreasuryDay] | None = None,
                meetings: list[date] | None = None,
                tips: list[RealYieldDay] | None = None) -> tuple[list[RiskGroup], list[str]]:
    grouped = defaultdict(list)
    missing = []
    for position in positions:
        key = position.instrumentId
        snapshot = snapshots.get(key)
        if not snapshot or snapshot.instrument.id != key:
            missing.append(key)
            continue
        instrument, meta = snapshot.instrument, snapshot.marketMeta
        currency = (instrument.quote or instrument.currency).strip().upper()
        history = trailing_completed_closes(snapshot, now, sessions + 1)
        if not history or not currency:
            missing.append(key)
            continue
        latest = history[-1]
        demo = meta.source == DEMO_SOURCE
        stale = meta.status != "fresh" or (not demo and (
            latest.sessionDate != current_price_session(instrument.assetClass, now) or meta.through > now
        ))
        member = RiskMember(instrumentId=key, source=meta.source, snapshotId=snapshot.snapshotId,
                            windowStart=history[0].sessionDate, availableSessions=len(history) - 1,
                            priceDate=latest.sessionDate, stale=stale, cmf20=chaikin_flow(history, 20))
        grouped[instrument.assetClass, currency, demo].append((member, history, latest.close * position.quantity))

    groups = []
    for (asset, currency, demo), rows in sorted(grouped.items()):
        members, histories, values = zip(*rows)
        group = RiskGroup(assetClass=asset, currency=currency, demo=demo, members=list(members), cpiReactions=[])
        _attribute(group, list(histories), list(values), sessions, releases or [], rates, meetings or [], tips)
        groups.append(group)
    return groups, missing


def _risk_inputs(source: ResearchStore, now: datetime):
    """Read optional context in one WAL snapshot, including the statement decisions."""
    keys = ("treasury", "tips", "fomc")

    def empty(state: FeedState):
        return [RiskSource(source=key, state=state) for key in keys], [], [], [], {}

    if source.path:
        if not source.path.is_file():
            return empty("empty")
        source = ResearchStore(source.path, read_only=True)
    try:
        with source.connect() as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_research_feed'").fetchone():
                return empty("empty")
            sources = []
            series = {}
            for key in keys:
                feed = snapshot_feed(db, key, now)
                info = RiskSource(source=key, state=feed.state, fetchedAt=feed.fetchedAt)
                sources.append(info)
                batch = feed.batch
                series[key] = []
                if not batch or not feed.fetchedAt:
                    continue
                if key == "treasury":
                    rows = batch.rates or []
                    valid = all(-20 <= row.twoYearPct <= 100 and -20 <= row.tenYearPct <= 100 for row in rows)
                elif key == "tips":
                    rows = batch.tips or []
                    valid = all(-20 <= row.realPct <= 100 for row in rows)
                else:
                    rows = batch.meetings or []
                    valid = len(rows) <= 16
                days = rows if key == "fomc" else [row.sessionDate for row in rows]
                if (not valid or not days or days != sorted(set(days))
                        or days[-1] > feed.fetchedAt.astimezone(UTC).date()):
                    info.state = "unavailable"
                    continue
                info.through = days[-1]
                info.observations = len(rows)
                series[key] = rows
            decisions = {}
            for day in series["fomc"]:
                feed = snapshot_feed(db, decision_key(day), now)
                decision = feed.batch.decision if feed.batch else None
                if (decision and decision.dateOfStatement == day and feed.fetchedAt
                        and day <= feed.fetchedAt.astimezone(UTC).date()):
                    decisions[day] = decision
            return sources, series["treasury"], series["tips"], series["fomc"], decisions
    except (DatabaseError, OSError):
        # An optional public file cannot make the user's investment ledger unavailable.
        return empty("unavailable")


def portfolio_review(store: ResearchStore, now: datetime, sessions: int, days: int, *,
                     public_store: ResearchStore | None = None) -> RiskReview:
    since = now - timedelta(days=days)
    with store.connect() as db:
        ledger, snapshots = store.priced_ledger(db)
        flows = _trade_flows(db, since, now)
    real = [s for s in snapshots.values() if s.marketMeta.source != DEMO_SOURCE]
    releases = store.cpi_releases(now) if real else []
    sources, rates, tips, meetings, decisions = [], [], [], [], {}
    if any(s.instrument.assetClass == "equity" for s in real):
        sources, rates, tips, meetings, decisions = _risk_inputs(public_store or store, now)
    groups, missing = risk_groups(ledger.positions, snapshots, now, sessions, releases, rates, meetings, tips)
    for group in groups:
        for event in group.fomcReactions:
            event.decision = decisions.get(event.dayZero)
    return RiskReview(publicSources=sources, asOf=now, revision=ledger.revision, sessions=sessions, groups=groups, missing=missing,
                      leveraged=[p.instrumentId for p in ledger.positions if p.leverage != 1],
                      flowSince=since, flows=flows)
