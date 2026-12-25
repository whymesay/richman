"""A cursor page of taker fills. Net buying is not a change in open interest."""

from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from .models import UtcDatetime
from .polymarket_source import DEMO_MARKETS, DEMO_OPEN, DemoPolymarket, PublicPolymarket, UpstreamUnavailable


WALLET = r"^0x[0-9a-fA-F]{40}$"
Wallet = Annotated[str, StringConstraints(pattern=WALLET, to_lower=True)]
Window = Literal["day", "week", "month", "all"]


class Trader(BaseModel):
    wallet: Wallet
    name: str | None
    rank: int
    pnl: float
    volume: float


def demo_wallet(index: int) -> str:
    return "0x" + "abc"[index % 3] * 40


async def leaders(source, window: Window) -> list[Trader]:
    if isinstance(source, DemoPolymarket):
        return [Trader(wallet=demo_wallet(i), name=f"样例钱包 {i + 1}", rank=i + 1,
                       pnl=14400 / (i + 1), volume=120000 / (i + 1)) for i in range(3)]
    return [Trader(wallet=row.wallet, name=None if (row.user_name or "").lower().startswith(row.wallet.lower())
                   else row.user_name, rank=row.rank, pnl=row.pnl, volume=row.volume)
            for row in await source.leaderboard(window)]


class MarketTrade(BaseModel):
    wallet: Wallet
    id: str
    conditionId: str
    question: str
    outcome: str
    outcomeIndex: Literal[0, 1]
    side: Literal["BUY", "SELL"]
    price: float = Field(ge=0, le=1)
    shares: float = Field(gt=0)
    amount: float = Field(gt=0)
    tradedAt: UtcDatetime
    transactionHash: str | None


class MarketFlow(BaseModel):
    conditionId: str
    question: str
    outcome: str
    outcomeIndex: Literal[0, 1]
    buyAmount: float
    sellAmount: float
    netBuy: float
    count: int


class TradeSample(BaseModel):
    source: Literal["polymarket", "demo"]
    asOf: UtcDatetime
    hasMore: bool
    nextCursor: str | None = None
    trades: list[MarketTrade]


class TradeActivity(TradeSample):
    windowMinutes: int
    minimum: int
    flows: list[MarketFlow]


def fixture(now: datetime, condition_id: str | None, minimum: int, wallet: str | None) -> TradeSample:
    trades = []
    if not condition_id or condition_id == DEMO_OPEN:
        for i, (age, side, index, price, shares) in enumerate((
            (1, "BUY", 0, .47, 40000), (4, "SELL", 1, .53, 25000), (7, "SELL", 0, .46, 6000),
            (12, "BUY", 1, .54, 3500), (14, "BUY", 0, .44, 40000), (78, "SELL", 0, .41, 1500),
        )):
            if price * shares >= minimum and (not wallet or wallet == demo_wallet(i)):
                trades.append(MarketTrade(
                    id=f"demo-{i}", wallet=demo_wallet(i), conditionId=DEMO_OPEN, question=DEMO_MARKETS[0]["question"],
                    outcome=("Yes", "No")[index], outcomeIndex=index, side=side, price=price, shares=shares,
                    amount=round(price * shares, 2), tradedAt=now - timedelta(minutes=age), transactionHash=None,
                ))
    return TradeSample(source="demo", asOf=now, hasMore=False, trades=trades)


async def read_sample(source, now: datetime, condition_id: str | None, minimum: int,
                      wallet: str | None, cursor: str | None) -> TradeSample:
    if isinstance(source, DemoPolymarket):
        return fixture(now, condition_id, minimum, wallet)
    if not isinstance(source, PublicPolymarket):
        raise UpstreamUnavailable
    page = await source.trade_page(condition_id, minimum, wallet, cursor)
    if page.has_more and (not page.next_cursor or page.next_cursor == cursor):
        raise UpstreamUnavailable
    trades = {}
    for fill in page.items:
        key = fill.condition_id.lower()
        if (condition_id and key != condition_id or wallet and fill.wallet.lower() != wallet
                or fill.outcome_index not in (0, 1) or not fill.outcome
                or not fill.title or not 0 < fill.price <= 1 or not 0 < fill.size < 10**15
                or fill.timestamp > now + timedelta(seconds=10)):
            continue
        amount = (fill.price * fill.size).quantize(Decimal("0.000001"))
        if amount <= 0 or amount < minimum:
            continue
        # A single transaction can contain fills on several assets and at several prices.
        identity = (fill.transaction_hash.lower(), key, fill.asset_id, fill.side, fill.wallet.lower(),
                    str(fill.price.normalize()), str(fill.size.normalize()))
        trade_id = sha256(repr(identity).encode()).hexdigest()
        trades[trade_id] = MarketTrade(
            id=trade_id, wallet=fill.wallet, conditionId=key, question=fill.title, outcome=fill.outcome, outcomeIndex=fill.outcome_index,
            side=fill.side, price=float(fill.price), shares=float(fill.size), amount=float(amount),
            tradedAt=fill.timestamp, transactionHash=fill.transaction_hash,
        )
    return TradeSample(source="polymarket", asOf=now, hasMore=page.has_more,
                       nextCursor=page.next_cursor if page.has_more else None,
                       trades=sorted(trades.values(), key=lambda trade: trade.tradedAt, reverse=True))


def activity(sample: TradeSample, minutes: int, minimum: int) -> TradeActivity:
    since = sample.asOf - timedelta(minutes=minutes)
    trades = [trade for trade in sample.trades if trade.tradedAt >= since]
    groups = {}
    for trade in trades:
        key = (trade.conditionId, trade.outcomeIndex)
        if key not in groups:
            groups[key] = MarketFlow(conditionId=trade.conditionId, question=trade.question, outcome=trade.outcome,
                                     outcomeIndex=trade.outcomeIndex, buyAmount=0, sellAmount=0, netBuy=0, count=0)
        flow = groups[key]
        if trade.side == "BUY":
            flow.buyAmount = round(flow.buyAmount + trade.amount, 6)
        else:
            flow.sellAmount = round(flow.sellAmount + trade.amount, 6)
        flow.count += 1
        flow.netBuy = round(flow.buyAmount - flow.sellAmount, 6)
    more = sample.hasMore and len(trades) == len(sample.trades)
    return TradeActivity(
        source=sample.source, asOf=sample.asOf, minimum=minimum, windowMinutes=minutes, trades=trades,
        hasMore=more, nextCursor=sample.nextCursor if more else None,
        flows=sorted(groups.values(), key=lambda flow: abs(flow.netBuy), reverse=True),
    )
