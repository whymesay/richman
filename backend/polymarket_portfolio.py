"""Public wallet analytics. Keep the official cumulative series separate from paged close samples."""

import asyncio
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from .models import UtcDatetime
from .polymarket_activity import Wallet
from .polymarket_source import DEMO_MARKETS, DEMO_OPEN, DemoPolymarket, UpstreamUnavailable

Period = Literal["1w", "1m", "all"]
PositionKind = Literal["OPEN", "REDEEMABLE", "CLOSED"]


class WalletPosition(BaseModel):
    assetId: str
    conditionId: str
    question: str
    outcome: str
    shares: float
    averagePrice: float
    currentPrice: float
    value: float
    realized: float
    unrealized: float
    lastEventAt: UtcDatetime | None


class PositionPage(BaseModel):
    status: PositionKind
    positions: list[WalletPosition]
    nextCursor: str | None


class PnlPoint(BaseModel):
    at: UtcDatetime
    realized: float


class Performance(BaseModel):
    source: Literal["demo", "polymarket"]
    wallet: Wallet
    asOf: UtcDatetime
    period: Period
    portfolioValue: float | None
    history: list[PnlPoint] | None
    holdings: PositionPage | None
    closed: PositionPage | None


def sample_positions(now, status):
    rows = []
    for i, pnl in enumerate({"OPEN": [480, -175], "CLOSED": [660, -210, 0, 500], "REDEEMABLE": []}[status]):
        closed = status == "CLOSED"
        rows.append(WalletPosition(
            assetId=str(i + 1), conditionId=DEMO_OPEN, question=DEMO_MARKETS[0]["question"],
            outcome=("Yes", "No")[i % 2], shares=0 if closed else 2000,
            averagePrice=(.23, .6175)[i % 2], currentPrice=(.47, .53)[i % 2],
            value=0 if closed else (940, 1060)[i], realized=pnl if closed else 0,
            unrealized=0 if closed else pnl, lastEventAt=now - timedelta(days=i, hours=1)))
    return PositionPage(status=status, positions=rows, nextCursor=None)


async def positions(source, wallet, status: PositionKind, period: Period, now: datetime, cursor=None):
    if isinstance(source, DemoPolymarket):
        return sample_positions(now, status)
    start = None
    if status == "CLOSED" and period != "all":
        start = now - timedelta(days=7 if period == "1w" else 30)
    page = await source.position_page(wallet, status, start, cursor)
    rows = {}
    for p in page.items:
        if p.wallet.lower() != wallet:
            raise UpstreamUnavailable
        if p.status.value != status or p.outcome_index not in (None, 0, 1) or not p.outcome:
            continue
        if start and p.last_event_at and p.last_event_at < start:
            continue
        rows[p.asset_id] = WalletPosition(
            assetId=p.asset_id, conditionId=p.condition_id.lower(), question=p.title or p.condition_id,
            outcome=p.outcome, shares=p.current_size, averagePrice=p.avg_price, currentPrice=p.current_price,
            value=p.current_value, realized=p.realized_pnl, unrealized=p.unrealized_pnl, lastEventAt=p.last_event_at)
    if page.has_more and (not page.next_cursor or page.next_cursor == cursor):
        raise UpstreamUnavailable
    return PositionPage(status=status, positions=list(rows.values()), nextCursor=page.next_cursor if page.has_more else None)


async def performance(source, wallet, period, now):
    if isinstance(source, DemoPolymarket):
        days = {"1w": 7, "1m": 30, "all": 60}[period]
        return Performance(source="demo", wallet=wallet, asOf=now, period=period, portfolioValue=2000,
                           history=[PnlPoint(at=now - timedelta(days=days-i), realized=1500 + a)
                                    for i, a in enumerate([0] * (days - 3) + [500, 500, 290, 950])],
                           holdings=sample_positions(now, "OPEN"), closed=sample_positions(now, "CLOSED"))

    async def optional(load):
        try:
            return await load
        except (UpstreamUnavailable, ValueError, OverflowError):
            return None

    async def history():
        series = await source.wallet_pnl(wallet, period)
        if series.wallet.lower() != wallet:
            raise UpstreamUnavailable
        points = {p.timestamp: PnlPoint(at=p.timestamp, realized=p.realized_market_pnl) for p in series.points}
        return [points[t] for t in sorted(points)]

    async def value():
        portfolio = await source.wallet_value(wallet)
        if portfolio.wallet.lower() != wallet:
            raise UpstreamUnavailable
        return float(portfolio.value)

    total, points, holdings, closed = await asyncio.gather(
        optional(value()), optional(history()), optional(positions(source, wallet, "OPEN", period, now)),
        optional(positions(source, wallet, "CLOSED", period, now)))
    if all(item is None for item in (total, points, holdings, closed)):
        raise UpstreamUnavailable
    return Performance(source="polymarket", wallet=wallet, asOf=now, period=period, portfolioValue=total,
                       history=points, holdings=holdings, closed=closed)
