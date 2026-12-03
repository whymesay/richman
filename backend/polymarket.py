import asyncio
import json
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from os import environ
from time import monotonic
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Request
from polymarket import AsyncPublicClient, Resolution
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from .models import ApiError, UtcDatetime
from .polymarket_alerts import watch_opportunities
from .polymarket_source import DemoPolymarket, PredictionSource, PublicPolymarket, UpstreamUnavailable


CONDITION_ID = r"^0x[0-9a-fA-F]{64}$"
SLUG = re.compile(r"[a-zA-Z0-9_-]+")
SOURCE_LINK = re.compile(r"https?://[^\s<>\[\]()\"'，。；！？、（）]+", re.IGNORECASE)
UTC_DATETIME = TypeAdapter(UtcDatetime)
Fraction = Annotated[float, Field(ge=0, le=1)]
TradingStatus = Literal["open", "closed", "unknown"]
ResolutionStatus = Literal["pending", "disputed", "settled", "unavailable"]
QuoteReason = Literal["one_sided", "invalid_book", "no_trade", "upstream_unavailable", "trading_closed", "no_asset"]


class PredictionMarket(BaseModel):
    conditionId: str
    question: str
    eventTitle: str | None
    eventSlug: str | None
    marketSlug: str | None
    marketUrl: str | None
    source: Literal["demo", "polymarket"]
    marketEndUtc: UtcDatetime | None
    tradingStatus: TradingStatus
    outcomeLabels: tuple[str, str]


class OutcomeQuote(BaseModel):
    label: str
    assetId: str | None
    method: Literal["midpoint", "last_trade", "unavailable"] = "unavailable"
    price: Fraction | None = None
    impliedProbability: Fraction | None = Field(default=None, description="Fraction from 0 to 1. Multiply by 100 to display percent.")
    spread: Fraction | None = None
    asOf: UtcDatetime | None = None
    bookAt: UtcDatetime | None = None
    bidSize: float | None = None
    askSize: float | None = None
    tradeAt: UtcDatetime | None = None
    reason: QuoteReason | None = None


class OutcomePayout(BaseModel):
    label: str
    fraction: Fraction


class SettlementResult(BaseModel):
    payouts: tuple[OutcomePayout, OutcomePayout]
    winningOutcome: str | None
    resolvedAt: UtcDatetime | None


class PredictionDetail(PredictionMarket):
    rulesText: str | None
    clarifications: list[str] | None = Field(description="Null when published clarifications could not be checked.")
    resolutionSourceName: str | None
    resolutionSourceUrls: list[str]
    resolutionStatus: ResolutionStatus
    settlementResult: SettlementResult | None
    outcomes: tuple[OutcomeQuote, OutcomeQuote]


class TtlCache[K, V]:
    def __init__(self, ttl: int, elapsed: Callable[[], float]):
        self.ttl = ttl
        self.elapsed = elapsed
        self.values: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self.locks = tuple(asyncio.Lock() for _ in range(16))

    async def read(self, key: K, load: Callable[[], Awaitable[V]]) -> V:
        async with self.locks[hash(key) % len(self.locks)]:
            current = self.values.get(key)
            if current and self.elapsed() < current[0]:
                self.values.move_to_end(key)
                return current[1]
            value = await load()
            self.values[key] = (self.elapsed() + self.ttl, value)
            self.values.move_to_end(key)
            if len(self.values) > 256:
                self.values.popitem(last=False)
            return value


def string_pair(raw: object) -> tuple[str, str] | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, list) and len(raw) == 2:
        first, second = raw
        if all(isinstance(item, str) and item.strip() for item in raw) and first != second:
            return first, second
    return None


def safe_text(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw.strip() else None


def source_links(raw: str | None) -> list[str]:
    links = []
    for match in SOURCE_LINK.finditer(raw or ""):
        link = match.group().rstrip(".,;:!?。")
        try:
            url = urlsplit(link)
            if url.hostname and url.username is None:
                links.append(link)
        except ValueError:
            continue
    return links


def market_summary(row: dict[str, Any], source: Literal["demo", "polymarket"]) -> PredictionMarket | None:
    condition_id = safe_text(row.get("conditionId"))
    question = safe_text(row.get("question"))
    labels = string_pair(row.get("outcomes"))
    if condition_id is None or re.fullmatch(CONDITION_ID, condition_id) is None or question is None or labels is None:
        return None
    events = row.get("events")
    event = events[0] if isinstance(events, list) and events and isinstance(events[0], dict) else {}
    event_slug, market_slug = safe_text(event.get("slug")), safe_text(row.get("slug"))
    market_url = None
    if source == "polymarket" and event_slug and market_slug and SLUG.fullmatch(event_slug) and SLUG.fullmatch(market_slug):
        path = event_slug if event_slug == market_slug else f"{event_slug}/{market_slug}"
        market_url = f"https://polymarket.com/event/{path}"
    try:
        market_end = UTC_DATETIME.validate_python(row["endDate"]) if row.get("endDate") else None
    except ValidationError:
        market_end = None
    trading: TradingStatus = "unknown"
    if row.get("closed") is True or row.get("acceptingOrders") is False:
        trading = "closed"
    elif row.get("closed") is False and row.get("acceptingOrders") is True:
        trading = "open"
    return PredictionMarket(
        conditionId=condition_id.lower(), question=question, eventTitle=safe_text(event.get("title")),
        eventSlug=event_slug, marketSlug=market_slug, marketUrl=market_url, source=source,
        marketEndUtc=market_end, tradingStatus=trading, outcomeLabels=labels,
    )


def valid_price(value: Decimal | None) -> bool:
    return value is not None and value.is_finite() and 0 <= value <= 1


def settlement(row: Resolution, labels: tuple[str, str]) -> SettlementResult | None:
    payouts = row.payouts
    if payouts is None or not all(valid_price(value) for value in payouts) or sum(payouts) != 1:
        return None
    return SettlementResult(
        payouts=(OutcomePayout(label=labels[0], fraction=float(payouts[0])), OutcomePayout(label=labels[1], fraction=float(payouts[1]))),
        winningOutcome=labels[payouts.index(Decimal(1))] if Decimal(1) in payouts else None,
        resolvedAt=row.resolved_at,
    )


class PredictionMarkets:
    def __init__(
        self,
        source: PredictionSource,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        elapsed: Callable[[], float] = monotonic,
    ):
        self.source = source
        self.now = now
        self.markets = TtlCache[str | None, list[dict[str, Any]]](60, elapsed)
        self.notes = TtlCache[str, list[str]](60, elapsed)
        self.resolutions = TtlCache[str, Resolution | None](60, elapsed)
        self.quotes = TtlCache[tuple[str, str, str], OutcomeQuote](30, elapsed)

    async def list(self) -> list[PredictionMarket]:
        rows = await self.markets.read(None, self.source.markets)
        markets = {}
        for row in rows:
            if market := market_summary(row, self.source.name):
                markets.setdefault(market.conditionId, market)
        return list(markets.values())[:30]

    async def _quote(self, condition_id: str, asset_id: str, label: str) -> OutcomeQuote:
        async def load() -> OutcomeQuote:
            book = await self.source.book(condition_id, asset_id)
            collected = self.now()
            bid, ask = book.bid, book.ask
            fields = {"label": label, "assetId": asset_id, "asOf": collected,
                      "bookAt": book.observed_at,
                      "bidSize": float(book.bid_size) if book.bid_size is not None else None,
                      "askSize": float(book.ask_size) if book.ask_size is not None else None}
            if bid is None or ask is None:
                return OutcomeQuote(**fields, reason="one_sided")
            if not valid_price(bid) or not valid_price(ask) or bid > ask:
                return OutcomeQuote(**fields, reason="invalid_book")
            spread = ask - bid
            if spread <= Decimal("0.10"):
                price, method = (ask + bid) / 2, "midpoint"
            else:
                price, method = await self.source.last_trade(asset_id), "last_trade"
                fields["asOf"] = self.now()
                if price is None or not valid_price(price):
                    return OutcomeQuote(**fields, spread=float(spread), reason="no_trade")
            return OutcomeQuote(**fields, spread=float(spread), method=method, price=float(price), impliedProbability=float(price))

        try:
            return await self.quotes.read((condition_id, asset_id, label), load)
        except UpstreamUnavailable:
            return OutcomeQuote(label=label, assetId=asset_id, reason="upstream_unavailable")

    async def detail(self, condition_id: str) -> PredictionDetail | None:
        rows = await self.markets.read(condition_id, lambda: self.source.markets(condition_id))
        row = next((row for row in rows if (safe_text(row.get("conditionId")) or "").lower() == condition_id), None)
        market = market_summary(row, self.source.name) if row is not None else None
        if market is None:
            return None
        labels = market.outcomeLabels
        rules = safe_text(row.get("description"))
        declared_source = safe_text(row.get("resolutionSource"))
        declared_links = source_links(declared_source)
        market_id = str(row.get("id") or "")
        assets = string_pair(row.get("positionIds" if row.get("version") == "v2" else "clobTokenIds"))
        if row.get("version") is None and not row.get("clobTokenIds"):
            assets = string_pair(row.get("positionIds"))

        async def notes() -> list[str] | None:
            try:
                return await self.notes.read(market_id, lambda: self.source.clarifications(market_id)) if market_id.isdecimal() else None
            except UpstreamUnavailable:
                return None

        async def resolution() -> tuple[ResolutionStatus, SettlementResult | None]:
            try:
                result = await self.resolutions.read(condition_id, lambda: self.source.resolution(condition_id))
            except UpstreamUnavailable:
                return "unavailable", None
            if result is not None and result.status == "resolved":
                return "settled", settlement(result, labels)
            if result is not None and result.status in {"challenged", "disputed", "arbitration"}:
                return "disputed", None
            return "pending", None

        clarifications, (status, result) = await asyncio.gather(notes(), resolution())
        trading_status = "closed" if status == "settled" else market.tradingStatus
        if trading_status == "open" and assets is not None:
            first, second = await asyncio.gather(
                self._quote(condition_id, assets[0], labels[0]),
                self._quote(condition_id, assets[1], labels[1]),
            )
        else:
            reason: QuoteReason = "trading_closed" if trading_status == "closed" else "no_asset" if assets is None else "upstream_unavailable"
            first = OutcomeQuote(label=labels[0], assetId=assets[0] if assets else None, reason=reason)
            second = OutcomeQuote(label=labels[1], assetId=assets[1] if assets else None, reason=reason)
        summary = market.model_dump(exclude={"tradingStatus"})
        return PredictionDetail(
            **summary, tradingStatus=trading_status, rulesText=rules, clarifications=clarifications,
            resolutionSourceName=None if declared_links else declared_source,
            resolutionSourceUrls=list(dict.fromkeys(declared_links + source_links(rules))),
            resolutionStatus=status, settlementResult=result, outcomes=(first, second),
        )


@asynccontextmanager
async def prediction_lifespan(app: FastAPI):
    mode = environ.get("RICHMAN_POLYMARKET_MODE", "demo")
    if mode == "demo":
        app.state.prediction_markets = PredictionMarkets(DemoPolymarket())
        yield
    elif mode == "live":
        async with AsyncPublicClient() as sdk, httpx.AsyncClient(base_url="https://gamma-api.polymarket.com", timeout=5) as gamma:
            source = PublicPolymarket(gamma, sdk)
            app.state.prediction_markets = PredictionMarkets(source)
            async with watch_opportunities(source):
                yield
    else:
        raise ValueError("RICHMAN_POLYMARKET_MODE must be demo or live")


def get_prediction_markets(request: Request) -> PredictionMarkets:
    return request.app.state.prediction_markets


router = APIRouter(prefix="/api/v1/prediction-markets", tags=["Prediction markets"])
Service = Annotated[PredictionMarkets, Depends(get_prediction_markets)]
UNAVAILABLE = {"model": ApiError, "description": "Official market metadata unavailable (prediction_markets_unavailable)."}


@router.get("", responses={503: UNAVAILABLE}, summary="List binary prediction markets")
async def list_prediction_markets(service: Service) -> list[PredictionMarket]:
    try:
        return await service.list()
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_markets_unavailable") from error


@router.get(
    "/{conditionId}", summary="Get a binary prediction market by condition ID",
    responses={404: {"model": ApiError, "description": "Unknown or unsupported market (prediction_market_not_found)."}, 503: UNAVAILABLE},
)
async def get_prediction_market(conditionId: Annotated[str, Path(pattern=CONDITION_ID)], service: Service) -> PredictionDetail:
    try:
        market = await service.detail(conditionId.lower())
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_markets_unavailable") from error
    if market is None:
        raise HTTPException(404, "prediction_market_not_found")
    return market
