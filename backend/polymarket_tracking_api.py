from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .models import ApiError, UtcDatetime
from .polymarket import CONDITION_ID
from .polymarket_activity import WALLET, TradeActivity, Trader, Wallet, Window
from .polymarket_archive import FlowHistory, Watch, archive, history, watches
from .polymarket_consensus import ConsensusBoard, board
from .polymarket_portfolio import Performance, Period, PositionKind, PositionPage, positions
from .polymarket_source import InvalidCursor, UpstreamUnavailable
from .research_api import Engine, Markets

router = APIRouter(prefix="/api/v1/prediction-markets", tags=["Prediction markets"])


@router.get("/trades", responses={
    400: {"model": ApiError, "description": "Unknown trade cursor or incompatible filters."},
    503: {"model": ApiError, "description": "Trade data unavailable."},
})
async def market_trades(
    service: Markets, engine: Engine,
    conditionId: Annotated[str | None, Query(pattern=CONDITION_ID)] = None,
    wallet: Annotated[str | None, Query(pattern=WALLET)] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    minimum: Annotated[int, Query(ge=0, le=100_000_000)] = 1000,
    minutes: Annotated[int, Query(ge=1, le=43200)] = 60,
) -> TradeActivity:
    try:
        page = await service.directory_vendor().trades(conditionId.lower() if conditionId else None, minimum, minutes,
                                                       wallet.lower() if wallet else None, cursor)
        if page.source == "polymarket" and page.trades:
            await run_in_threadpool(archive, engine.store, page)
        return page
    except InvalidCursor as error:
        raise HTTPException(400, "invalid_trade_cursor") from error
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_trades_unavailable") from error


class WalletBoard(BaseModel):
    source: Literal["demo", "polymarket"]
    asOf: UtcDatetime
    leaders: list[Trader]
    unavailable: bool
    watches: list[Watch]


class WalletName(BaseModel):
    name: str = Field(max_length=60)


def vendor_for(markets):
    try:
        return markets.directory_vendor()
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_trades_unavailable") from error


@router.get("/wallets/{wallet}/performance")
async def wallet_performance(wallet: Wallet, markets: Markets, period: Period = "1m") -> Performance:
    try:
        return await vendor_for(markets).wallet_performance(wallet, period)
    except UpstreamUnavailable as error:
        raise HTTPException(503, "wallet_performance_unavailable") from error


@router.get("/wallets/{wallet}/positions")
async def wallet_positions(
    wallet: Wallet, markets: Markets, status: PositionKind,
    asOf: UtcDatetime, period: Period = "1m",
    cursor: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
) -> PositionPage:
    vendor = vendor_for(markets)
    try:
        return await positions(vendor.source, wallet, status, period, asOf, cursor)
    except (ValueError, OverflowError, UpstreamUnavailable) as error:
        raise HTTPException(503, "wallet_positions_unavailable") from error


@router.get("/consensus")
def wallet_consensus(
    markets: Markets, engine: Engine,
    windowMinutes: Annotated[int, Query(ge=1, le=60)] = 15,
    minWallets: Annotated[int, Query(ge=2, le=100)] = 2,
    minimum: Annotated[int, Query(ge=0, le=100_000_000)] = 100,
) -> ConsensusBoard:
    vendor = vendor_for(markets)
    return board(engine.store, vendor.source.name, vendor.now(), windowMinutes, minimum, minWallets)


@router.get("/wallets")
async def wallet_board(engine: Engine, markets: Markets, window: Window = "month") -> WalletBoard:
    vendor = vendor_for(markets)
    source = vendor.source.name
    unavailable = False
    try:
        leaders = await vendor.leaderboard(window)
    except (UpstreamUnavailable, ValueError):
        leaders, unavailable = [], True
    now = vendor.now()
    return WalletBoard(source=source, asOf=now, leaders=leaders, unavailable=unavailable,
                       watches=await run_in_threadpool(watches, engine.store, source, now))


@router.put("/wallets/{wallet}", status_code=204)
def watch_wallet(wallet: Wallet, draft: WalletName, engine: Engine, markets: Markets) -> Response:
    vendor = vendor_for(markets)
    with engine.store.connect() as db:
        db.execute("""
            INSERT INTO market_wallet VALUES (?,?,?,?)
            ON CONFLICT(source,wallet) DO UPDATE SET name=CASE WHEN excluded.name='' THEN market_wallet.name ELSE excluded.name END
        """, (vendor.source.name, wallet, draft.name.strip(), vendor.now().timestamp()))
    return Response(status_code=204)


@router.delete("/wallets/{wallet}", status_code=204)
def unwatch_wallet(wallet: Wallet, engine: Engine, markets: Markets) -> Response:
    source = vendor_for(markets).source.name
    with engine.store.connect() as db:
        db.execute("DELETE FROM market_wallet WHERE source=? AND wallet=?", (source, wallet))
        if source == "polymarket":
            db.execute("DELETE FROM wallet_sync WHERE wallet=?", (wallet,))
            db.execute("DELETE FROM market_live_buy WHERE wallet=?", (wallet,))
    return Response(status_code=204)


@router.get("/flow-history")
def flow_history(
    engine: Engine, markets: Markets,
    conditionId: Annotated[str | None, Query(pattern=CONDITION_ID)] = None,
    wallet: Annotated[str | None, Query(pattern=WALLET)] = None,
    minutes: Annotated[int, Query(ge=1, le=43200)] = 1440,
    minimum: Annotated[int, Query(ge=0, le=100_000_000)] = 1000,
    outcome: Annotated[int | None, Query(ge=0, le=1)] = None,
) -> FlowHistory:
    vendor = vendor_for(markets)
    return history(engine.store, vendor.source.name, vendor.now(), minutes, minimum,
                   conditionId.lower() if conditionId else None, wallet.lower() if wallet else None, outcome)
