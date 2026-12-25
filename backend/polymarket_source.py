import asyncio
import re
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx
from polymarket import AsyncPublicClient, Event, Market, OrderBook, PolymarketError, Resolution
from polymarket.models.clob.market_events import MarketBookPayload
from pydantic import ValidationError

from .polymarket_translation import HAN, TranslationUnavailable, search_english
from .provider_permissions import PermissionGate, response_retry_after


MarketTopic = Literal["finance", "economy", "crypto", "politics", "geopolitics", "tech", "sports", "weather", "science"]
MarketOrder = Literal["default", "liquidity", "volume", "total", "newest", "soon", "rising", "falling"]
HistoryInterval = Literal["1d", "1w", "1m"]
HISTORY_BUCKETS: dict[HistoryInterval, int] = {"1d": 300, "1w": 1800, "1m": 10800}
# Official Gamma tag IDs, resolved via /tags/slug/{slug}. Keep tag lookups out of the request path.
TOPIC_TAGS: dict[MarketTopic, str] = {
    "finance": "120", "economy": "100328", "crypto": "21", "politics": "2", "geopolitics": "100265",
    "tech": "1401", "sports": "1", "weather": "84", "science": "74",
}
ORDER_FIELDS = {
    "liquidity": "liquidityNum", "volume": "volume24hr", "total": "volumeNum", "newest": "createdAt",
    "soon": "endDate", "rising": "oneDayPriceChange", "falling": "oneDayPriceChange",
}


@dataclass(frozen=True)
class DirectoryQuery:
    topic: MarketTopic | None = None
    order: MarketOrder = "default"
    closed: bool = False
    search: str = ""
    cursor: str | None = None
    event: str | None = None

    @property
    def official_only(self) -> bool:
        return bool(self.topic or self.search or self.event or self.closed or self.order != "default")


@dataclass
class DirectoryRows:
    rows: list[dict[str, Any]]
    next_cursor: str | None = None


class InvalidCursor(Exception):
    pass


class UpstreamUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Book:
    bid: Decimal | None
    ask: Decimal | None
    observed_at: datetime | None = None
    bid_size: Decimal | None = None
    ask_size: Decimal | None = None

    @staticmethod
    def from_snapshot(result: OrderBook | MarketBookPayload) -> "Book":
        bids = [level for level in result.bids if level.size > 0 and level.price.is_finite() and 0 <= level.price <= 1]
        asks = [level for level in result.asks if level.size > 0 and level.price.is_finite() and 0 <= level.price <= 1]
        bid = max((level.price for level in bids), default=None)
        ask = min((level.price for level in asks), default=None)
        return Book(bid, ask, result.timestamp,
                    sum((level.size for level in bids if level.price == bid), Decimal(0)) if bid is not None else None,
                    sum((level.size for level in asks if level.price == ask), Decimal(0)) if ask is not None else None)


class PredictionSource(Protocol):
    @property
    def name(self) -> Literal["demo", "polymarket"]: ...

    async def markets(self, condition_id: str | None = None) -> list[dict[str, Any]]: ...
    async def clarifications(self, market_id: str) -> list[str]: ...
    async def resolution(self, condition_id: str) -> Resolution | None: ...
    async def book(self, condition_id: str, asset_id: str) -> Book: ...
    async def last_trade(self, asset_id: str) -> Decimal | None: ...


class PublicPolymarket:
    name: Literal["polymarket"] = "polymarket"

    def __init__(self, gamma: httpx.AsyncClient, client: AsyncPublicClient):
        self.gamma = gamma
        self.client = client

    async def markets(self, condition_id: str | None = None) -> list[dict[str, Any]]:
        if condition_id is None:
            return (await self.directory(DirectoryQuery(), datetime.now(UTC))).rows
        payload = await self._gamma("/markets/keyset", {"closed": "any", "condition_ids": condition_id})
        return self._rows(payload.get("markets"))

    async def selection(self, ids: tuple[str, ...], chinese: bool = False) -> list[dict[str, Any]]:
        params = httpx.QueryParams({"condition_ids": ids, "limit": str(len(ids)), "closed": "any"})
        if chinese:
            params = params.set("locale", "zh")
        payload = await self._gamma("/markets/keyset", params)
        return self._rows(payload.get("markets"))

    async def _gamma(self, path: str, params: dict[str, str] | httpx.QueryParams) -> dict[str, Any]:
        try:
            response = await self.gamma.get(path, params=params)
            if path.startswith("/events/slug/") and response.status_code == 404:
                return {}
            if "after_cursor" in params and response.status_code in (400, 422):
                raise InvalidCursor
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise UpstreamUnavailable from error
        if not isinstance(payload, dict):
            raise UpstreamUnavailable
        return payload

    @staticmethod
    def _rows(rows: object) -> list[dict[str, Any]]:
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise UpstreamUnavailable
        return rows

    async def directory(self, query: DirectoryQuery, now: datetime) -> DirectoryRows:
        if query.event:
            return await self._event(query)
        if query.search:
            return await self._search(query)
        default = "closedTime" if query.closed else "volume24hr"
        params = {
            "closed": str(query.closed).lower(), "limit": "50",
            "order": ORDER_FIELDS.get(query.order, default),
            "ascending": str(query.order in ("soon", "falling")).lower(),
        }
        if query.topic:
            params["tag_id"] = TOPIC_TAGS[query.topic]
        # The keyset cursor is bound to the original filters, including the time boundary.
        since = ""
        if query.cursor:
            match = re.fullmatch(r"gamma:(\d{0,10}):(.+)", query.cursor)
            if not match:
                raise InvalidCursor
            since, params["after_cursor"] = match.groups()
        if query.order in ("soon", "rising", "falling") and not query.closed:
            since = since or str(int(now.timestamp()))
            params["end_date_min"] = datetime.fromtimestamp(int(since), UTC).isoformat()
        payload = await self._gamma("/markets/keyset", params)
        cursor = payload.get("next_cursor")
        if cursor is not None and (not isinstance(cursor, str) or not cursor or cursor == params.get("after_cursor")):
            raise UpstreamUnavailable
        return DirectoryRows(self._rows(payload.get("markets")), f"gamma:{since}:{cursor}" if cursor else None)

    def _contracts(self, event: dict[str, Any], closed: bool) -> list[dict[str, Any]]:
        parent = {"slug": event.get("slug"), "title": event.get("title")}
        return [{**row, "events": [parent]} for row in self._rows(event.get("markets", []))
                if row.get("closed") is closed]

    async def _event(self, query: DirectoryQuery) -> DirectoryRows:
        event = await self._gamma(f"/events/slug/{query.event}", {})
        if not event:
            return DirectoryRows([])
        if event.get("slug") != query.event:
            raise UpstreamUnavailable
        return DirectoryRows(self._contracts(event, query.closed))

    async def _search(self, query: DirectoryQuery) -> DirectoryRows:
        # Public search paginates events. Keep sibling contracts together and retain event links.
        page = 1
        if query.cursor:
            match = re.fullmatch(r"search:([1-9]\d{0,7})", query.cursor)
            if not match:
                raise InvalidCursor
            page = int(match[1])
        keyword = query.search
        if HAN.search(keyword):
            try:
                keyword = await asyncio.to_thread(search_english, keyword)
            except TranslationUnavailable:
                pass  # Gamma can still match some untranslated phrases.
        params = {
            "q": keyword, "page": str(page), "limit_per_type": "5",
            "events_status": "closed" if query.closed else "active",
        }
        if query.topic:
            params["events_tag"] = query.topic
        payload = await self._gamma("/public-search", params)
        pagination = payload.get("pagination")
        if not isinstance(pagination, dict) or type(pagination.get("hasMore")) is not bool:
            raise UpstreamUnavailable
        rows = []
        for event in self._rows(payload.get("events", [])):
            if query.topic and not any(str(tag.get("id")) == TOPIC_TAGS[query.topic]
                                       for tag in self._rows(event.get("tags", []))):
                continue
            rows.extend(self._contracts(event, query.closed))
        return DirectoryRows(rows, f"search:{page + 1}" if pagination["hasMore"] else None)

    @staticmethod
    async def _sdk[T](request: Awaitable[T]) -> T:
        try:
            async with asyncio.timeout(5):
                return await request
        except (PolymarketError, TimeoutError) as error:
            raise UpstreamUnavailable from error

    async def events_by_creation(self) -> AsyncIterator[Event]:
        events = self.client.list_events(
            order="createdAt", ascending=False, version=("v1", "v2"), page_size=100,
        ).iter_items()
        while (event := await self._sdk(anext(events, None))) is not None:
            yield event

    async def clarifications(self, market_id: str) -> list[str]:
        notes = []
        pages = self.client.list_market_clarifications(market_ids=market_id, page_size=100)
        try:
            async with asyncio.timeout(5):
                async for note in pages.iter_items():
                    if str(note.market_id) == market_id and note.state == "success" and note.show_in_frontend is not False:
                        if note.content:
                            notes.append(note.content)
        except (PolymarketError, TimeoutError) as error:
            raise UpstreamUnavailable from error
        return notes

    async def resolution(self, condition_id: str) -> Resolution | None:
        rows = await self._sdk(self.client.get_resolutions(condition_ids=condition_id))
        return next((row for row in rows if row.condition_id == condition_id), None)

    async def book(self, condition_id: str, asset_id: str) -> Book:
        result = await self._sdk(self.client.get_order_book(asset_id=asset_id))
        if result.asset_id != asset_id or result.condition_id != condition_id:
            raise UpstreamUnavailable
        return Book.from_snapshot(result)

    async def market_by_slug(self, slug: str) -> Market:
        return await self._sdk(self.client.get_market(slug=slug))

    async def order_books(self, asset_ids: tuple[str, str]) -> tuple[OrderBook, ...]:
        return await self._sdk(self.client.get_order_books(asset_ids=asset_ids))

    async def wallet_pnl(self, wallet, period):
        return await self._sdk(self.client.get_user_pnl(user=wallet, interval=period, fidelity="1d"))

    async def wallet_value(self, wallet):
        return await self._sdk(self.client.get_portfolio_value(user=wallet))

    async def position_page(self, wallet, status, start, cursor):
        try:
            pages = self.client.list_positions(
                user=wallet, status=status, page_size=100, start=start,
                sort_by="TIMESTAMP" if status == "CLOSED" else "CURRENT_VALUE",
                sort_direction="DESC", include_archived=True if status != "CLOSED" else None,
            )
            if cursor:
                pages = pages.from_cursor(cursor)
            return await self._sdk(pages.first_page())
        except (PolymarketError, OverflowError, ValueError) as error:
            raise UpstreamUnavailable from error

    async def leaderboard(self, window):
        pages = self.client.list_trader_leaderboard(window=window, sort_by="PNL", page_size=30)
        return (await self._sdk(pages.first_page())).items

    async def trade_page(self, condition_id: str | None, minimum: int, wallet: str | None, cursor: str | None):
        try:
            pages = self.client.list_trades(
                condition_id=condition_id, user=wallet, taker_only=True, page_size=500, full_history=bool(wallet),
                filter_type="CASH" if minimum else None, filter_amount=minimum or None,
            )
            if cursor:
                pages = pages.from_cursor(cursor)
            return await self._sdk(pages.first_page())
        except (ValidationError, ValueError, OverflowError) as error:
            raise UpstreamUnavailable from error

    async def price_history(self, asset_id: str, interval: HistoryInterval) -> list[tuple[datetime, Decimal, int]]:
        pages = self.client.list_price_history(
            asset_id=asset_id, interval=interval, bucket_seconds=HISTORY_BUCKETS[interval], page_size=400,
        )
        points = []
        try:
            async with asyncio.timeout(6):
                async for point in pages.iter_items():
                    if len(points) >= 400:
                        raise UpstreamUnavailable
                    points.append((point.timestamp, point.price, point.resolution_seconds))
        except (PolymarketError, TimeoutError, ValidationError, OverflowError) as error:
            raise UpstreamUnavailable from error
        return points

    async def last_trade(self, asset_id: str) -> Decimal | None:
        trade = await self._sdk(self.client.get_last_trade_price(asset_id=asset_id))
        return trade.price if trade is not None else None


class SkewtapePolymarket:
    name: Literal["polymarket"] = "polymarket"

    def __init__(self, client: httpx.AsyncClient, key: str, permissions: PermissionGate | None = None):
        self.client = client
        self.key = key
        self.permissions = permissions or PermissionGate()

    async def _page(self, path: str, params: dict[str, str]) -> tuple[list[dict[str, Any]], str | None]:
        capability = f"skewtape:{path}"
        try:
            self.permissions.ensure(capability)
            response = await self.client.get(
                f"/v1/{path}", params={"venue": "polymarket", **params}, headers={"X-API-Key": self.key},
            )
            if response.status_code in (401, 403, 451):
                self.permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
                raise UpstreamUnavailable
            if response.status_code == 429:
                self.permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
                raise UpstreamUnavailable
            response.raise_for_status()
            payload = response.json(parse_float=Decimal)
        except (httpx.HTTPError, ValueError) as error:
            raise UpstreamUnavailable from error
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise UpstreamUnavailable
        cursor = payload.get("next_cursor")
        if cursor is not None and (not isinstance(cursor, str) or not cursor):
            raise UpstreamUnavailable
        return rows, cursor

    async def markets(self, condition_id: str | None = None) -> list[dict[str, Any]]:
        if condition_id is None:
            return (await self.directory(DirectoryQuery())).rows
        rows, _ = await self._page("markets", {"market_id": condition_id})
        return self._markets(rows, condition_id)

    async def directory(self, query: DirectoryQuery) -> DirectoryRows:
        params = {"status": "open", "sort": "updated_at", "order": "desc", "limit": "50"}
        if query.cursor:
            params["cursor"] = query.cursor.removeprefix("skewtape:")
        rows, cursor = await self._page("markets", params)
        if cursor and cursor == params.get("cursor"):
            raise UpstreamUnavailable
        return DirectoryRows(self._markets(rows), f"skewtape:{cursor}" if cursor else None)

    @staticmethod
    def _markets(rows: list[dict[str, Any]], condition_id: str | None = None) -> list[dict[str, Any]]:
        markets = []
        for row in rows:
            market_id = row.get("market_id")
            if row.get("venue") != "polymarket" or row.get("blocked") is True or not isinstance(market_id, str):
                continue
            if condition_id is not None and market_id.lower() != condition_id:
                continue
            outcomes = row.get("outcomes")
            if not isinstance(outcomes, list) or len(outcomes) != 2 or not all(isinstance(outcome, dict) for outcome in outcomes):
                continue
            status = row.get("status")
            markets.append({
                "conditionId": market_id, "question": row.get("question"), "description": row.get("rules_text"),
                "slug": row.get("slug"), "endDate": row.get("close_at"), "lastTradeAt": row.get("last_trade_at"),
                "outcomes": [outcome.get("label") for outcome in outcomes],
                "clobTokenIds": [outcome.get("token_id") for outcome in outcomes],
                "closed": status in ("closed", "resolved", "voided"), "acceptingOrders": True if status == "open" else None,
            })
        return markets

    async def resolution_event(self, condition_id: str) -> dict[str, Any] | None:
        rows, cursor = await self._page("resolutions", {"market_id": condition_id, "order": "desc"})
        current = [row for row in rows if row.get("venue") == "polymarket" and row.get("market_id") == condition_id
                   and row.get("is_current") is True]
        if len(current) == 1:
            return current[0]
        if current or cursor or any(row.get("venue") == "polymarket" and row.get("market_id") == condition_id for row in rows):
            raise UpstreamUnavailable
        return None

    async def latest_fills(
        self, condition_id: str, stamp: datetime, assets: tuple[str, str],
    ) -> dict[str, tuple[datetime, Decimal]]:
        prices: dict[str, tuple[datetime, Decimal]] = {}
        end = stamp + timedelta(microseconds=1)
        for lookback in (timedelta(seconds=5), timedelta(minutes=30), timedelta(days=1)):
            start = stamp - lookback
            params = {"market_id": condition_id, "from": start.isoformat(), "to": end.isoformat(), "limit": "1000"}
            segment: dict[str, tuple[datetime, Decimal]] = {}
            for _ in range(2):
                try:
                    rows, cursor = await self._page("fills", params)
                except UpstreamUnavailable:
                    if prices:
                        return prices
                    raise
                for row in rows:
                    token = row.get("token_id")
                    if (row.get("venue") != "polymarket" or row.get("market_id") != condition_id
                            or row.get("blocked") is True or token not in assets or token in prices):
                        continue
                    try:
                        traded = datetime.fromisoformat(row.get("ts"))
                    except (TypeError, ValueError):
                        continue
                    raw = row.get("price")
                    if (traded.utcoffset() is None or not start <= traded < end or type(raw) not in (Decimal, int)
                            or not Decimal(raw).is_finite() or not 0 <= raw <= 1):
                        continue
                    if token not in segment or traded >= segment[token][0]:
                        segment[token] = traded, Decimal(raw)
                if cursor is None:
                    break
                params["cursor"] = cursor
            else:
                # 上游按时间正序返回，缺页时无法确认该段中最后一笔成交。
                if prices:
                    return prices
                raise UpstreamUnavailable
            prices.update(segment)
            if len(prices) == len(assets):
                break
            end = start
        return prices


DEMO_OPEN = "0x" + "01".zfill(64)
DEMO_SETTLED = "0x" + "02".zfill(64)
DEMO_MARKETS = [
    {
        "conditionId": DEMO_OPEN,
        "id": "1",
        "slug": "synthetic-station-reading",
        "events": [{"title": "样例观测站", "slug": "synthetic-observatory"}],
        "question": "样例观测站的读数会高于 100 吗？",
        "outcomes": ["Yes", "No"],
        "outcomePrices": ["0.47", "0.53"],
        "updatedAt": "2026-12-01T12:00:00Z",
        "volume24hr": 12340.50,
        "liquidityNum": 8700.25,
        "oneDayPriceChange": 0.035,
        "clobTokenIds": ["9007199254740993", "9007199254740992"],
        "description": "以 2026-12-01 21:00 UTC 的样例读数为准。超过 100 为 Yes，等于或低于 100 为 No。",
        "resolutionSource": "样例观测站",
        "endDate": "2026-12-01T22:00:00Z",
        "closed": False,
        "acceptingOrders": True,
    },
    {
        "conditionId": DEMO_SETTLED,
        "id": "2",
        "slug": "synthetic-station-archive",
        "events": [{"title": "样例观测站", "slug": "synthetic-observatory"}],
        "question": "样例观测站是否按时发布读数？",
        "outcomes": ["Yes", "No"],
        "description": "样例读数须在 2026-11-30 21:00 UTC 前发布，否则结算为 No。",
        "resolutionSource": "样例观测站档案",
        "endDate": "2026-11-30T21:00:00Z",
        "closed": True,
        "acceptingOrders": False,
    },
]


class DemoPolymarket:
    name: Literal["demo"] = "demo"

    async def markets(self, condition_id: str | None = None) -> list[dict[str, Any]]:
        return [row for row in DEMO_MARKETS if condition_id is None or row["conditionId"] == condition_id]

    async def clarifications(self, market_id: str) -> list[str]:
        return ["读数恰好等于 100 时为 No。"] if market_id == "1" else []

    async def resolution(self, condition_id: str) -> Resolution | None:
        if condition_id != DEMO_SETTLED:
            return None
        return Resolution.parse_response({
            "condition_id": condition_id, "status": "resolved", "extended_review": False,
            "was_disputed": False, "new_version_q": False, "last_update_timestamp": "2026-11-30T21:10:00Z",
            "payouts": [1000000, 0], "resolved_at": "2026-11-30T21:10:00Z",
        })

    async def book(self, condition_id: str, asset_id: str) -> Book:
        if asset_id == "9007199254740993":
            return Book(Decimal("0.42"), Decimal("0.52"))
        return Book(Decimal("0.43"), Decimal("0.57"))

    async def last_trade(self, asset_id: str) -> Decimal | None:
        return Decimal("0.53")
