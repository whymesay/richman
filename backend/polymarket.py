import asyncio
import json
import re
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from secrets import token_urlsafe
from time import monotonic
from typing import Annotated, Any, Literal
from urllib.parse import quote, unquote, urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Response, WebSocket
from polymarket import AsyncPublicClient, PolymarketError, Resolution
from polymarket.models.clob.market_events import (
    MarketBestBidAskEvent, MarketBookEvent, MarketLastTradePriceEvent, MarketPriceChangeEvent, MarketResolvedEvent,
)
from polymarket.streams import MarketSpec
from pydantic import BaseModel, Field, PrivateAttr, TypeAdapter, ValidationError
from starlette.requests import HTTPConnection

from .credentials import ApiCredential
from .live import FeedInactive, FeedUnavailable, relay_live
from .models import ApiError, UtcDatetime
from .polymarket_activity import TradeActivity, TradeSample, Trader, Window, activity, leaders, read_sample
from .polymarket_alerts import watch_opportunities
from .polymarket_portfolio import Performance, performance
from .polymarket_source import (
    HISTORY_BUCKETS, Book, DemoPolymarket, DirectoryQuery, DirectoryRows, HistoryInterval, InvalidCursor, MarketOrder,
    MarketTopic, PredictionSource, PublicPolymarket, SkewtapePolymarket, UpstreamUnavailable,
)
from .polymarket_translation import HAN, TranslationUnavailable, rules_chinese, translate
from .provider_permissions import PermissionGate
from .vendor_config import vendor_order


PREDICTION_VENDORS = ("polymarket", "skewtape")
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


Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class MarketPreview(BaseModel):
    """Directory data only. Never used for settlement, depth, research signals, or alerts."""
    updatedAt: UtcDatetime
    outcomePrices: tuple[Fraction, Fraction] | None
    volume24h: Amount | None
    liquidity: Amount | None
    priceChange24h: Annotated[float, Field(ge=-1, le=1)] | None = Field(
        description="First outcome price change as a fraction. Multiply by 100 for percentage points.",
    )


class ListedMarket(PredictionMarket):
    preview: MarketPreview | None
    totalVolume: Amount | None


@dataclass
class DirectoryPage:
    markets: list[ListedMarket]
    next_cursor: str | None
    provider: Literal["demo", "polymarket", "skewtape"]


class MarketSelection(BaseModel):
    conditionIds: list[Annotated[str, Field(pattern=CONDITION_ID)]] = Field(min_length=1, max_length=50)

    def ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(item.lower() for item in self.conditionIds))


class ChineseTitle(BaseModel):
    conditionId: str
    question: str | None
    eventSlug: str | None
    eventTitle: str | None


class ChineseRules(BaseModel):
    conditionId: str
    original: str
    translation: str


def _localized_titles(markets: list[PredictionMarket]) -> list[ChineseTitle]:
    missing = list(dict.fromkeys(text for market in markets for text in (market.question, market.eventTitle)
                                 if text and not HAN.search(text) and re.search("[a-zA-Z]", text)))
    translated = {}
    if missing:
        try:
            translated = dict(zip(missing, translate(missing), strict=True))
        except TranslationUnavailable:
            pass

    def localized(text: str | None) -> str | None:
        if not text or HAN.search(text):
            return text
        return translated.get(text)

    return [ChineseTitle(conditionId=item.conditionId, question=localized(item.question),
                         eventSlug=item.eventSlug, eventTitle=localized(item.eventTitle)) for item in markets]


class HistoryPrice(BaseModel):
    observedAt: UtcDatetime
    price: Fraction
    resolutionSeconds: int = Field(ge=0)


class MarketHistory(BaseModel):
    conditionId: str
    assetId: str
    label: str
    interval: HistoryInterval
    points: list[HistoryPrice]


class OutcomeQuote(BaseModel):
    label: str
    assetId: str | None
    method: Literal["midpoint", "last_trade", "unavailable"] = "unavailable"
    price: Fraction | None = None
    impliedProbability: Fraction | None = Field(default=None, description="Fraction from 0 to 1. Multiply by 100 to display percent.")
    spread: Fraction | None = None
    asOf: UtcDatetime | None = None
    bookAt: UtcDatetime | None = None
    bestBid: Fraction | None = None
    bestAsk: Fraction | None = None
    bidSize: float | None = None
    askSize: float | None = None
    tradeAt: UtcDatetime | None = None
    reason: QuoteReason | None = None


class OutcomePayout(BaseModel):
    label: str
    fraction: Fraction


class SettlementResult(BaseModel):
    payouts: tuple[OutcomePayout, OutcomePayout] | None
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
    _official_source: PublicPolymarket | None = PrivateAttr(default=None)


class LiveOutcomeQuote(OutcomeQuote):
    lastTradePrice: Fraction | None = None


class LiveMarketQuotes(BaseModel):
    type: Literal["quotes"] = "quotes"
    outcomes: list[LiveOutcomeQuote]


class LiveMarketResolved(BaseModel):
    type: Literal["resolved"] = "resolved"
    winningOutcome: str | None
    resolvedAt: UtcDatetime | None


class TtlCache[K, V]:
    def __init__(self, ttl: int, elapsed: Callable[[], float], capacity: int = 256):
        self.capacity = capacity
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
            if len(self.values) > self.capacity:
                self.values.popitem(last=False)
            return value

    async def discard(self, key: K) -> None:
        async with self.locks[hash(key) % len(self.locks)]:
            self.values.pop(key, None)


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


def _catalog_prices(raw: object) -> tuple[float, float] | None:
    try:
        if isinstance(raw, str):
            raw = json.loads(raw)
        if not isinstance(raw, list) or len(raw) != 2 or any(type(item) not in (str, float, int) for item in raw):
            return None
        first, second = (Decimal(str(item)) for item in raw)
        if not all(value.is_finite() and 0 <= value <= 1 for value in (first, second)):
            return None
        if abs(first + second - 1) > Decimal("0.0001"):
            return None
        return float(first), float(second)
    except (ValueError, InvalidOperation):
        return None


def _amount(value: object) -> float | None:
    return value if type(value) in (int, float) and 0 <= value <= 1e20 else None


def _preview(row: dict[str, Any], market: PredictionMarket, now: datetime) -> MarketPreview | None:
    if market.tradingStatus != "open" or not isinstance(row.get("updatedAt"), str):
        return None
    try:
        stamp = UTC_DATETIME.validate_python(row["updatedAt"])
    except ValidationError:
        return None
    if market.source != "demo" and (
        not now - timedelta(days=1) <= stamp <= now + timedelta(minutes=5)
        or (market.marketEndUtc is not None and market.marketEndUtc <= now)
    ):
        return None
    volume = _amount(row.get("volume24hr"))
    liquidity = _amount(row.get("liquidityNum"))
    prices = _catalog_prices(row.get("outcomePrices"))
    change = row.get("oneDayPriceChange")
    if prices is None or type(change) not in (int, float) or not -1 <= change <= 1:
        change = None
    if prices is None and volume is None and liquidity is None:
        return None
    return MarketPreview(updatedAt=stamp, outcomePrices=prices, volume24h=volume, liquidity=liquidity, priceChange24h=change)


def valid_price(value: Decimal | None) -> bool:
    return value is not None and value.is_finite() and 0 <= value <= 1


def _book_values(bid: Decimal | None, ask: Decimal | None) -> tuple[Decimal | None, Decimal | None, QuoteReason | None]:
    if bid is None or ask is None:
        return None, None, "one_sided"
    if not valid_price(bid) or not valid_price(ask) or bid > ask:
        return None, None, "invalid_book"
    spread = ask - bid
    return spread, (bid + ask) / 2 if spread <= Decimal("0.10") else None, None


@dataclass
class _LiveOutcome:
    label: str
    asset_id: str
    book: Book | None = None
    last_trade: Decimal | None = None
    trade_at: datetime | None = None
    trade_lookup: Literal["pending", "done", "failed"] = "pending"
    quote: LiveOutcomeQuote | None = None

    def set_book(self, book: Book) -> bool:
        previous = self.book.observed_at if self.book else None
        if previous is not None and (book.observed_at is None or book.observed_at < previous):
            return False
        if book == self.book:
            return False
        self.book = book
        return True

    def top(self, bid: Decimal | None, ask: Decimal | None, timestamp: datetime | None) -> bool:
        # The CLOB uses 0 and 1 as the empty bid and ask in top-of-book updates.
        return self.set_book(Book(bid if bid != 0 else None, ask if ask != 1 else None, timestamp))

    def trade(self, price: Decimal | None, timestamp: datetime | None) -> bool:
        if self.trade_at is not None and (timestamp is None or timestamp < self.trade_at):
            return False
        if not valid_price(price) or (timestamp == self.trade_at and price == self.last_trade):
            return False
        self.last_trade = price
        self.trade_at = timestamp
        return True

    async def update(self, source: PublicPolymarket, now: Callable[[], datetime]) -> None:
        if self.book is None:
            return
        bid, ask = self.book.bid, self.book.ask
        spread, price, reason = _book_values(bid, ask)
        method = "unavailable"
        if reason is None:
            if price is not None:
                method = "midpoint"
            else:
                if self.last_trade is None and self.trade_lookup == "pending":
                    try:
                        self.trade(await source.last_trade(self.asset_id), None)
                    except UpstreamUnavailable:
                        self.trade_lookup = "failed"
                    else:
                        self.trade_lookup = "done"
                price = self.last_trade
                if price is not None:
                    method = "last_trade"
                else:
                    reason = "upstream_unavailable" if self.trade_lookup == "failed" else "no_trade"
        self.quote = LiveOutcomeQuote(
            label=self.label, assetId=self.asset_id, method=method, price=price, impliedProbability=price,
            spread=spread, reason=reason, asOf=now(), bookAt=self.book.observed_at, tradeAt=self.trade_at,
            bestBid=bid if valid_price(bid) else None, bestAsk=ask if valid_price(ask) else None,
            bidSize=self.book.bid_size, askSize=self.book.ask_size, lastTradePrice=self.last_trade,
        )


def settlement(row: Resolution, labels: tuple[str, str]) -> SettlementResult | None:
    payouts = row.payouts
    if payouts is None or not all(valid_price(value) for value in payouts) or sum(payouts) != 1:
        return None
    return SettlementResult(
        payouts=(OutcomePayout(label=labels[0], fraction=float(payouts[0])), OutcomePayout(label=labels[1], fraction=float(payouts[1]))),
        winningOutcome=labels[payouts.index(Decimal(1))] if Decimal(1) in payouts else None,
        resolvedAt=row.resolved_at,
    )


class _PredictionVendor:
    def __init__(
        self,
        source: PredictionSource | SkewtapePolymarket,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        elapsed: Callable[[], float] = monotonic,
    ):
        self.source = source
        self.now = now
        self.markets = TtlCache[str, list[dict[str, Any]]](60, elapsed)
        self.selections = TtlCache[tuple[str, ...], list[dict[str, Any]]](60, elapsed, capacity=16)
        self.titles = TtlCache[tuple[str, ...], list[ChineseTitle]](3600, elapsed, capacity=64)
        self.trade_samples = TtlCache[tuple, TradeSample](20, elapsed, capacity=24)
        self.trade_cursors = OrderedDict()
        self.wallet_cache = TtlCache[tuple, Performance](45, elapsed, capacity=32)
        self.rankings = TtlCache[Window, list[Trader]](300, elapsed)
        self.catalog = TtlCache[DirectoryQuery, DirectoryRows](60, elapsed, capacity=32)
        self.resolutions = TtlCache[str, Resolution | dict[str, Any] | None](60, elapsed)
        self.history_cache = TtlCache[tuple[str, str, HistoryInterval], list[HistoryPrice]](120, elapsed)
        if isinstance(source, SkewtapePolymarket):
            self.fills = TtlCache[tuple[str, datetime, tuple[str, str]], dict[str, tuple[datetime, Decimal]]](30, elapsed)
        else:
            self.notes = TtlCache[str, list[str]](60, elapsed)
            self.quotes = TtlCache[tuple[str, str, str], OutcomeQuote](30, elapsed)

    async def directory(self, query: DirectoryQuery) -> DirectoryPage:
        source = self.source

        async def load() -> DirectoryRows:
            if isinstance(source, PublicPolymarket):
                return await source.directory(query, self.now())
            if isinstance(source, SkewtapePolymarket):
                return await source.directory(query)
            return DirectoryRows(await source.markets())

        page = await self.catalog.read(query, load)
        provider = "skewtape" if isinstance(source, SkewtapePolymarket) else source.name
        return DirectoryPage(self._listed(page.rows, query.closed), page.next_cursor, provider)

    def _listed(self, rows: list[dict[str, Any]], closed: bool = False) -> list[ListedMarket]:
        markets = {}
        now = self.now()
        for row in rows:
            if market := market_summary(row, self.source.name):
                if self.source.name == "demo" and closed and market.tradingStatus != "closed":
                    continue
                markets.setdefault(market.conditionId, ListedMarket(
                    **market.model_dump(), preview=_preview(row, market, now), totalVolume=_amount(row.get("volumeNum")),
                ))
        return list(markets.values())

    async def wallet_performance(self, wallet, period):
        return await self.wallet_cache.read((wallet, period), lambda: performance(self.source, wallet, period, self.now()))

    async def leaderboard(self, window: Window) -> list[Trader]:
        return await self.rankings.read(window, lambda: leaders(self.source, window))

    async def trades(self, condition_id: str | None, minimum: int, minutes: int,
                     wallet: str | None = None, cursor: str | None = None) -> TradeActivity:
        # Bind upstream cursors to their original scope and clock. Never slide the window mid-scan.
        scope = (condition_id, minimum, wallet)
        start = self.now()
        upstream = None
        if cursor:
            state = self.trade_cursors.get(cursor)
            if not state or state[:2] != (scope, minutes):
                raise InvalidCursor
            start, upstream = state[2:]

        async def load() -> TradeSample:
            return await read_sample(self.source, start, condition_id, minimum, wallet, upstream)

        sample = await self.trade_samples.read((*scope, cursor), load)
        page = activity(sample, minutes, minimum)
        if page.nextCursor:
            token = token_urlsafe(24)
            self.trade_cursors[token] = (scope, minutes, page.asOf, page.nextCursor)
            if len(self.trade_cursors) > 4096:
                self.trade_cursors.popitem(last=False)
            page.nextCursor = token
        return page

    async def selection(self, ids: tuple[str, ...]) -> list[ListedMarket]:
        source = self.source
        if isinstance(source, PublicPolymarket):
            rows = await self.selections.read(ids, lambda: source.selection(ids))
        elif isinstance(source, DemoPolymarket):
            rows = await source.markets()
        else:
            raise UpstreamUnavailable
        found = {item.conditionId: item for item in self._listed(rows)}
        return [found[key] for key in ids if key in found]

    async def chinese_titles(self, ids: tuple[str, ...]) -> list[ChineseTitle]:
        source = self.source
        if not isinstance(source, PublicPolymarket):
            return []

        async def load() -> list[ChineseTitle]:
            rows = await source.selection(ids, chinese=True)
            markets = [market for row in rows if (market := market_summary(row, source.name)) and market.conditionId in ids]
            return await asyncio.to_thread(_localized_titles, markets)

        titles = await self.titles.read(ids, load)
        # A failed model download must not make the retry button serve cached failures.
        if any(item.question is None for item in titles) or len(titles) < len(ids):
            await self.titles.discard(ids)
        return titles

    async def history(self, condition_id: str, outcome: int, interval: HistoryInterval) -> MarketHistory | None:
        source = self.source
        if not isinstance(source, PublicPolymarket):
            return None
        market = await self.detail(condition_id, metadata_only=True)
        if market is None:
            return None
        selected = market.outcomes[outcome]
        asset_id = selected.assetId
        if not asset_id:
            return None

        async def load() -> list[HistoryPrice]:
            series = await source.price_history(asset_id, interval)
            now = self.now()
            # The first sample can be the start of the bucket containing the window boundary.
            start = now - timedelta(days={"1d": 1, "1w": 7, "1m": 31}[interval], seconds=HISTORY_BUCKETS[interval])
            points = {}
            for stamp, price, resolution in series:
                if not valid_price(price) or stamp > now or resolution not in (0, HISTORY_BUCKETS[interval]):
                    raise UpstreamUnavailable
                if stamp < start:
                    continue
                point = HistoryPrice(observedAt=stamp, price=float(price), resolutionSeconds=resolution)
                if stamp in points and points[stamp] != point:
                    raise UpstreamUnavailable
                points[stamp] = point
            if series and not points:
                raise UpstreamUnavailable
            return [points[stamp] for stamp in sorted(points)]

        points = await self.history_cache.read((condition_id, asset_id, interval), load)
        return MarketHistory(conditionId=condition_id, assetId=asset_id, label=selected.label, interval=interval, points=points)

    async def _quote(self, source: PredictionSource, condition_id: str, asset_id: str, label: str) -> OutcomeQuote:
        async def load() -> OutcomeQuote:
            book = await source.book(condition_id, asset_id)
            collected = self.now()
            bid, ask = book.bid, book.ask
            fields = {"label": label, "assetId": asset_id, "asOf": collected,
                      "bookAt": book.observed_at,
                      "bestBid": float(bid) if valid_price(bid) else None,
                      "bestAsk": float(ask) if valid_price(ask) else None,
                      "bidSize": float(book.bid_size) if book.bid_size is not None else None,
                      "askSize": float(book.ask_size) if book.ask_size is not None else None}
            spread, price, reason = _book_values(bid, ask)
            if reason is not None:
                return OutcomeQuote(**fields, reason=reason)
            method = "midpoint"
            if price is None:
                price, method = await source.last_trade(asset_id), "last_trade"
                fields["asOf"] = self.now()
                if price is None or not valid_price(price):
                    return OutcomeQuote(**fields, spread=float(spread), reason="no_trade")
            return OutcomeQuote(**fields, spread=float(spread), method=method, price=float(price), impliedProbability=float(price))

        try:
            return await self.quotes.read((condition_id, asset_id, label), load)
        except UpstreamUnavailable:
            return OutcomeQuote(label=label, assetId=asset_id, reason="upstream_unavailable")

    async def _fill_quotes(
        self, source: SkewtapePolymarket, condition_id: str, assets: tuple[str, str], labels: tuple[str, str], raw_stamp: Any,
    ) -> tuple[OutcomeQuote, OutcomeQuote]:
        reason: QuoteReason = "no_trade"
        prices = {}
        try:
            stamp = UTC_DATETIME.validate_python(raw_stamp) if isinstance(raw_stamp, str) else None
            if stamp is not None and stamp <= self.now():
                prices = await self.fills.read((condition_id, stamp, assets), lambda: source.latest_fills(condition_id, stamp, assets))
        except (ValidationError, OverflowError, UpstreamUnavailable):
            reason = "upstream_unavailable"

        def quote(label: str, asset: str) -> OutcomeQuote:
            trade = prices.get(asset)
            if trade is None:
                return OutcomeQuote(label=label, assetId=asset, reason=reason)
            stamp, price = trade
            return OutcomeQuote(label=label, assetId=asset, method="last_trade", price=float(price),
                                impliedProbability=float(price), asOf=stamp, tradeAt=stamp)

        return quote(labels[0], assets[0]), quote(labels[1], assets[1])

    async def detail(self, condition_id: str, *, outcome: str | None = None, metadata_only: bool = False) -> PredictionDetail | None:
        source = self.source
        rows = await self.markets.read(condition_id, lambda: source.markets(condition_id))
        for row in rows:
            if (safe_text(row.get("conditionId")) or "").lower() == condition_id and (market := market_summary(row, source.name)):
                break
        else:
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
            if metadata_only or isinstance(source, SkewtapePolymarket) or not market_id.isdecimal():
                return None
            try:
                return await self.notes.read(market_id, lambda: source.clarifications(market_id))
            except UpstreamUnavailable:
                return None

        async def resolution() -> tuple[ResolutionStatus, SettlementResult | None]:
            load = source.resolution_event if isinstance(source, SkewtapePolymarket) else source.resolution
            try:
                result = await self.resolutions.read(condition_id, lambda: load(condition_id))
            except UpstreamUnavailable:
                return "unavailable", None
            if isinstance(result, dict):
                event = result.get("event_type")
                if event == "resolved":
                    winner = result.get("outcome")
                    try:
                        resolved_at = UTC_DATETIME.validate_python(result.get("resolved_at"))
                    except ValidationError:
                        resolved_at = None
                    if winner in labels or resolved_at is not None:
                        return "settled", SettlementResult(
                            payouts=None, winningOutcome=winner if winner in labels else None, resolvedAt=resolved_at,
                        )
                    return "settled", None
                if event == "disputed":
                    return "disputed", None
                if event not in ("pending", "proposed", "reset"):
                    return "unavailable", None
            elif result is not None:
                if result.status == "resolved":
                    return "settled", settlement(result, labels)
                if result.status in {"challenged", "disputed", "arbitration"}:
                    return "disputed", None
            return "pending", None

        async def quotes(trading_status: TradingStatus) -> tuple[OutcomeQuote, OutcomeQuote]:
            if trading_status == "open" and assets is not None:
                if metadata_only:
                    return OutcomeQuote(label=labels[0], assetId=assets[0]), OutcomeQuote(label=labels[1], assetId=assets[1])
                if isinstance(source, SkewtapePolymarket):
                    return await self._fill_quotes(source, condition_id, assets, labels, row.get("lastTradeAt"))

                async def selected_quote(label: str, asset: str) -> OutcomeQuote:
                    if outcome is None or label.casefold() == outcome.casefold():
                        return await self._quote(source, condition_id, asset, label)
                    return OutcomeQuote(label=label, assetId=asset)

                first, second = await asyncio.gather(*(selected_quote(label, asset) for label, asset in zip(labels, assets)))
                return first, second
            reason: QuoteReason = "trading_closed" if trading_status == "closed" else "no_asset" if assets is None else "upstream_unavailable"
            return (OutcomeQuote(label=labels[0], assetId=assets[0] if assets else None, reason=reason),
                    OutcomeQuote(label=labels[1], assetId=assets[1] if assets else None, reason=reason))

        if outcome is None:
            clarifications, (status, result) = await asyncio.gather(notes(), resolution())
            trading_status = "closed" if status == "settled" else market.tradingStatus
            first, second = await quotes(trading_status)
        else:
            clarifications = None
            (status, result), (first, second) = await asyncio.gather(resolution(), quotes(market.tradingStatus))
            trading_status = "closed" if status == "settled" else market.tradingStatus
            if trading_status != market.tradingStatus:
                first, second = await quotes(trading_status)
        summary = market.model_dump(exclude={"tradingStatus"})
        detail = PredictionDetail(
            **summary, tradingStatus=trading_status, rulesText=rules, clarifications=clarifications,
            resolutionSourceName=None if declared_links else declared_source,
            resolutionSourceUrls=list(dict.fromkeys(declared_links + source_links(rules))),
            resolutionStatus=status, settlementResult=result, outcomes=(first, second),
        )
        if isinstance(source, PublicPolymarket):
            detail._official_source = source
        return detail


def _matching_settlement(primary: PredictionDetail, alternate: PredictionDetail) -> SettlementResult | None:
    result = alternate.settlementResult
    if result is None:
        return None
    labels = {quote.assetId: quote.label for quote in primary.outcomes if quote.assetId is not None}
    mapped = {quote.label: labels[quote.assetId] for quote in alternate.outcomes if quote.assetId in labels}
    payouts = None
    if result.payouts and len(mapped) == 2:
        fractions = {mapped[row.label]: row.fraction for row in result.payouts}
        first, second = primary.outcomeLabels
        payouts = (OutcomePayout(label=first, fraction=fractions[first]), OutcomePayout(label=second, fraction=fractions[second]))
    winner = mapped.get(result.winningOutcome) if result.winningOutcome else None
    if winner is None and payouts is None and result.resolvedAt is None:
        return None
    return SettlementResult(payouts=payouts, winningOutcome=winner, resolvedAt=result.resolvedAt)


class _SkewtapeVendor:
    def __init__(self, client: httpx.AsyncClient, read_credential: Callable[[], ApiCredential]):
        self.client = client
        self.read_credential = read_credential
        self._credential: ApiCredential | None = None
        self._vendor: _PredictionVendor | None = None
        self._permissions = PermissionGate()

    def _current(self) -> _PredictionVendor:
        credential = self.read_credential()
        if credential is not self._credential:
            # In-flight operations keep their original key and caches.
            self._permissions = PermissionGate()
            self._vendor = (_PredictionVendor(SkewtapePolymarket(self.client, credential.key, self._permissions))
                            if credential.key else None)
            self._credential = credential
        if self._vendor is None:
            raise UpstreamUnavailable
        return self._vendor

    async def directory(self, query: DirectoryQuery) -> DirectoryPage:
        return await self._current().directory(query)

    async def detail(self, condition_id: str) -> PredictionDetail | None:
        return await self._current().detail(condition_id)


class PredictionMarkets:
    def __init__(
        self, source: PredictionSource | _SkewtapeVendor, *fallbacks: PredictionSource | _SkewtapeVendor,
        now: Callable[[], datetime] = lambda: datetime.now(UTC), elapsed: Callable[[], float] = monotonic,
    ):
        self.source = source
        self.vendors = tuple(
            item if isinstance(item, _SkewtapeVendor) else _PredictionVendor(item, now=now, elapsed=elapsed)
            for item in (source, *fallbacks)
        )

    async def list(self, topic: MarketTopic | None = None) -> list[ListedMarket]:
        return (await self.directory(DirectoryQuery(topic=topic))).markets

    async def directory(self, query: DirectoryQuery) -> DirectoryPage:
        # Never send one provider's cursor to another or replace a filtered page with an unrelated feed.
        provider = None
        if query.cursor:
            prefix, _, token = query.cursor.partition(":")
            if not token or (prefix == "search") != bool(query.search) or prefix not in ("search", "gamma", "skewtape"):
                raise InvalidCursor
            provider = "skewtape" if prefix == "skewtape" else "polymarket"
            if query.official_only and provider == "skewtape":
                raise InvalidCursor
        empty = None
        failed = False
        for vendor in self.vendors:
            if isinstance(vendor, _SkewtapeVendor):
                if query.official_only or provider == "polymarket":
                    continue
            elif provider == "skewtape" or (
                not isinstance(vendor.source, PublicPolymarket) and (provider or query.topic or query.search or query.event)
            ):
                continue
            try:
                page = await vendor.directory(query)
            except UpstreamUnavailable:
                failed = True
                continue
            if page.markets or page.next_cursor or provider:
                return page
            empty = page
        if empty is not None:
            return empty
        if failed:
            raise UpstreamUnavailable
        if provider:
            raise InvalidCursor
        return DirectoryPage([], None, "demo" if isinstance(self.source, DemoPolymarket) else "skewtape")

    def directory_vendor(self) -> _PredictionVendor:
        for vendor in self.vendors:
            if isinstance(vendor, _PredictionVendor) and isinstance(vendor.source, (PublicPolymarket, DemoPolymarket)):
                return vendor
        raise UpstreamUnavailable

    async def history(self, condition_id: str, outcome: int, interval: HistoryInterval) -> MarketHistory | None:
        for vendor in self.vendors:
            if isinstance(vendor, _PredictionVendor) and isinstance(vendor.source, PublicPolymarket):
                return await vendor.history(condition_id.lower(), outcome, interval)
        return None

    async def probability_detail(self, condition_id: str, outcome: str) -> PredictionDetail | None:
        # 研究监控只使用带盘口时间和深度的指定结果报价。
        unavailable = False
        for vendor in self.vendors:
            if isinstance(vendor, _SkewtapeVendor):
                continue
            try:
                if detail := await vendor.detail(condition_id.lower(), outcome=outcome):
                    return detail
            except UpstreamUnavailable:
                unavailable = True
        if unavailable:
            raise UpstreamUnavailable
        return None

    async def detail(self, condition_id: str) -> PredictionDetail | None:
        condition_id = condition_id.lower()
        official_configured = any(not isinstance(vendor, _SkewtapeVendor) for vendor in self.vendors)
        authoritative_miss = False
        primary = None
        for vendor in self.vendors:
            try:
                detail = await vendor.detail(condition_id)
            except UpstreamUnavailable:
                continue
            if detail is None:
                authoritative_miss |= not official_configured or not isinstance(vendor, _SkewtapeVendor)
                continue
            if primary is None:
                primary = detail
            elif detail.resolutionStatus == "settled" and primary.resolutionStatus != "disputed":
                result = _matching_settlement(primary, detail)
                if primary.settlementResult is None or (result is not None and result.payouts is not None):
                    primary.settlementResult = result
                primary.resolutionStatus = "settled"
                primary.tradingStatus = "closed"
                first, second = primary.outcomes
                primary.outcomes = (
                    OutcomeQuote(label=first.label, assetId=first.assetId, reason="trading_closed"),
                    OutcomeQuote(label=second.label, assetId=second.assetId, reason="trading_closed"),
                )
            elif primary.resolutionStatus == "unavailable" and detail.resolutionStatus == "disputed":
                primary.resolutionStatus = "disputed"
            elif primary.tradingStatus == "open" and detail.tradingStatus == "open":
                alternate = {quote.assetId: quote for quote in detail.outcomes if quote.assetId is not None and quote.price is not None}
                first, second = primary.outcomes
                if first.price is None and first.assetId in alternate:
                    first = alternate[first.assetId].model_copy(update={"label": first.label})
                if second.price is None and second.assetId in alternate:
                    second = alternate[second.assetId].model_copy(update={"label": second.label})
                if first is not primary.outcomes[0] or second is not primary.outcomes[1]:
                    primary.outcomes = first, second
                    primary._official_source = None
            if primary.tradingStatus == "open":
                if all(quote.price is not None for quote in primary.outcomes):
                    return primary
            elif primary.resolutionStatus == "disputed" or (primary.settlementResult and primary.settlementResult.payouts):
                return primary
        if primary is None and not authoritative_miss:
            raise UpstreamUnavailable
        return primary

    async def live(self, condition_id: str) -> AsyncGenerator[LiveMarketQuotes | LiveMarketResolved, None]:
        for vendor in self.vendors:
            if isinstance(vendor, _PredictionVendor) and isinstance(vendor.source, PublicPolymarket):
                source = vendor.source
                break
        else:
            raise FeedInactive
        condition_id = condition_id.lower()
        try:
            market = await vendor.detail(condition_id, metadata_only=True)
            if market is None or market.tradingStatus != "open" or market.resolutionStatus == "settled":
                raise FeedInactive
            first, second = market.outcomes
            if first.assetId is None or second.assetId is None:
                raise FeedInactive
            outcomes = {quote.assetId: _LiveOutcome(quote.label, quote.assetId) for quote in (first, second)}
            spec = MarketSpec(asset_ids=(first.assetId, second.assetId), custom_feature_enabled=True)
            async with await source.client.subscribe(spec) as subscription:
                async for event in subscription:
                    if event.type not in {"book", "price_change", "best_bid_ask", "last_trade_price", "market_resolved"}:
                        continue
                    payload = event.payload
                    if payload.condition_id.lower() != condition_id:
                        continue
                    if isinstance(event, MarketResolvedEvent):
                        winner = outcomes.get(payload.winning_asset_id)
                        label = winner.label if winner is not None else payload.winning_outcome
                        await asyncio.gather(vendor.markets.discard(condition_id), vendor.resolutions.discard(condition_id))
                        yield LiveMarketResolved(
                            winningOutcome=label if label in market.outcomeLabels else None,
                            resolvedAt=payload.timestamp,
                        )
                        return
                    changed = set()
                    if isinstance(event, MarketPriceChangeEvent):
                        for change in payload.price_changes:
                            outcome = outcomes.get(change.asset_id)
                            fields = change.model_fields_set
                            if outcome is None or fields.isdisjoint(("best_bid", "best_ask")):
                                continue
                            prior_bid = outcome.book.bid if outcome.book else None
                            prior_ask = outcome.book.ask if outcome.book else None
                            bid = change.best_bid if "best_bid" in fields else prior_bid
                            ask = change.best_ask if "best_ask" in fields else prior_ask
                            if outcome.top(bid, ask, payload.timestamp):
                                changed.add(change.asset_id)
                    elif (outcome := outcomes.get(payload.asset_id)) is not None:
                        if isinstance(event, MarketBookEvent):
                            # A snapshot can repeat one last trade price across both tokens.
                            accepted = outcome.set_book(Book.from_snapshot(payload))
                        elif isinstance(event, MarketBestBidAskEvent):
                            accepted = outcome.top(payload.best_bid, payload.best_ask, payload.timestamp)
                        elif isinstance(event, MarketLastTradePriceEvent):
                            accepted = outcome.trade(payload.price, payload.timestamp)
                        else:
                            continue
                        if accepted:
                            changed.add(payload.asset_id)
                    for asset_id in changed:
                        await outcomes[asset_id].update(source, vendor.now)
                    if any(outcomes[asset_id].quote is not None for asset_id in changed):
                        yield LiveMarketQuotes(outcomes=[outcome.quote for outcome in outcomes.values() if outcome.quote is not None])
        except (UpstreamUnavailable, PolymarketError) as error:
            raise FeedUnavailable from error
        raise FeedUnavailable


@asynccontextmanager
async def prediction_lifespan(app: FastAPI):
    engine = app.state.research
    preferences = engine.feed_preferences
    order = preferences.orders.get("prediction", ()) if preferences else ()
    order = order or vendor_order("RICHMAN_PREDICTION_VENDORS", PREDICTION_VENDORS)
    if not order:
        engine.active_prediction_order = ("demo",)
        app.state.prediction_markets = PredictionMarkets(DemoPolymarket())
        yield
        return

    engine.active_prediction_order = order
    async with AsyncExitStack() as stack:
        sources: list[PredictionSource | _SkewtapeVendor] = []
        for vendor in order:
            if vendor == "polymarket":
                sdk = await stack.enter_async_context(AsyncPublicClient())
                gamma = await stack.enter_async_context(httpx.AsyncClient(base_url="https://gamma-api.polymarket.com", timeout=5))
                official = PublicPolymarket(gamma, sdk)
                sources.append(official)
                webhook = engine.integrations.values.get("RICHMAN_POLYMARKET_WEBHOOK_URL", "")
                await stack.enter_async_context(watch_opportunities(official, webhook))
            else:
                client = await stack.enter_async_context(httpx.AsyncClient(base_url="https://api.skewtape.com", timeout=5))
                sources.append(_SkewtapeVendor(client, lambda: app.state.credentials.get("skewtape")))
        app.state.prediction_markets = PredictionMarkets(sources[0], *sources[1:])
        yield


def get_prediction_markets(connection: HTTPConnection) -> PredictionMarkets:
    return connection.app.state.prediction_markets


router = APIRouter(prefix="/api/v1", tags=["Prediction markets"])
Service = Annotated[PredictionMarkets, Depends(get_prediction_markets)]
UNAVAILABLE = {"model": ApiError, "description": "Official market metadata unavailable (prediction_markets_unavailable)."}


@router.get("/prediction-markets", summary="List binary prediction markets", responses={
    200: {"headers": {
        "X-Next-Cursor": {"schema": {"type": "string"}, "description": "Pass unchanged as the cursor parameter. Absent on last page."},
        "X-Market-Provider": {"schema": {"type": "string", "enum": ["polymarket", "skewtape", "demo"]}},
    }},
    400: {"model": ApiError, "description": "Invalid cursor or incompatible filters."},
    503: UNAVAILABLE,
})
async def list_prediction_markets(
    service: Service, response: Response, topic: MarketTopic | None = None,
    order: MarketOrder = "default", closed: bool = False,
    search: Annotated[str, Query(max_length=120, description="Search official events in relevance order.")] = "",
    event: Annotated[str | None, Query(pattern=r"^[a-zA-Z0-9_-]{1,255}$", description="Exact official event slug.")] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=2048)] = None,
) -> list[ListedMarket]:
    if (event and (search.strip() or topic or cursor)) or ((event or search.strip()) and order != "default"):
        raise HTTPException(400, "invalid_market_filters")
    try:
        page = await service.directory(DirectoryQuery(
            topic=topic, order=order, closed=closed, search=search.strip(), event=event,
            cursor=unquote(cursor) if cursor else None,
        ))
    except InvalidCursor as error:
        raise HTTPException(400, "invalid_market_cursor") from error
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_markets_unavailable") from error
    response.headers["X-Market-Provider"] = page.provider
    if page.next_cursor:
        response.headers["X-Next-Cursor"] = quote(page.next_cursor, safe=":")
    return page.markets


class MarketMovers(BaseModel):
    source: Literal["demo", "polymarket"]
    asOf: UtcDatetime
    markets: list[ListedMarket]


@router.get("/prediction-markets/movers", responses={503: UNAVAILABLE})
async def market_movers(service: Service, topic: MarketTopic | None = None) -> MarketMovers:
    try:
        vendor = service.directory_vendor()
        pages = await asyncio.gather(*(vendor.directory(DirectoryQuery(order=order, topic=topic))
                                       for order in ("rising", "falling")))
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_markets_unavailable") from error
    rows = {row.conditionId: row for page in pages for row in page.markets
            if row.preview and row.preview.priceChange24h is not None and row.tradingStatus == "open"}
    return MarketMovers(source=vendor.source.name, asOf=vendor.now(),
                        markets=sorted(rows.values(), key=lambda row: abs(row.preview.priceChange24h), reverse=True))


@router.post("/prediction-markets/selection", responses={503: UNAVAILABLE})
async def selected_markets(selection: MarketSelection, service: Service) -> list[ListedMarket]:
    try:
        return await service.directory_vendor().selection(selection.ids())
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_markets_unavailable") from error


@router.post("/prediction-markets/titles-zh", responses={503: UNAVAILABLE})
async def chinese_titles(selection: MarketSelection, service: Service) -> list[ChineseTitle]:
    try:
        return await service.directory_vendor().chinese_titles(selection.ids())
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_markets_unavailable") from error


@router.get("/prediction-markets/{conditionId}/rules-zh", responses={
    404: {"model": ApiError, "description": "Original rules unavailable."},
    503: {"model": ApiError, "description": "Market or local translation unavailable."},
})
async def translate_rules(conditionId: Annotated[str, Path(pattern=CONDITION_ID)], service: Service) -> ChineseRules:
    try:
        detail = await service.detail(conditionId.lower())
        if not detail or not detail.rulesText:
            raise HTTPException(404, "prediction_rules_not_found")
        original = detail.rulesText
        translated = original if detail.source == "demo" else await asyncio.to_thread(rules_chinese, original)
        return ChineseRules(conditionId=detail.conditionId, original=original, translation=translated)
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_markets_unavailable") from error
    except TranslationUnavailable as error:
        raise HTTPException(503, "prediction_translation_unavailable") from error


@router.get(
    "/prediction-markets/{conditionId}/history", summary="Read historical prices for one binary outcome",
    responses={404: {"model": ApiError, "description": "No official market or outcome token."},
               503: {"model": ApiError, "description": "Price history unavailable."}},
)
async def prediction_history(
    conditionId: Annotated[str, Path(pattern=CONDITION_ID)], service: Service,
    outcome: Annotated[int, Query(ge=0, le=1)] = 0, interval: HistoryInterval = "1w",
) -> MarketHistory:
    try:
        result = await service.history(conditionId, outcome, interval)
    except UpstreamUnavailable as error:
        raise HTTPException(503, "prediction_history_unavailable") from error
    if result is None:
        raise HTTPException(404, "prediction_history_not_found")
    return result


@router.get(
    "/prediction-markets/{conditionId}", summary="Get a binary prediction market by condition ID",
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


@router.websocket("/live/prediction-markets/{conditionId}")
async def live_prediction_market(socket: WebSocket, conditionId: Annotated[str, Path(pattern=CONDITION_ID)], service: Service) -> None:
    await relay_live(socket, service.live(conditionId))
