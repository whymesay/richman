import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Awaitable, Literal, Protocol

import httpx
from polymarket import AsyncPublicClient, Event, Market, OrderBook, PolymarketError, Resolution


class UpstreamUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Book:
    bid: Decimal | None
    ask: Decimal | None
    observed_at: datetime | None = None
    bid_size: Decimal | None = None
    ask_size: Decimal | None = None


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
        # The SDK's closed filter is boolean. Gamma also accepts closed=any with an ID.
        params = (
            {"closed": "any", "condition_ids": condition_id}
            if condition_id is not None
            else {"closed": "false", "limit": "50", "order": "liquidityNum", "ascending": "false"}
        )
        try:
            response = await self.gamma.get("/markets/keyset", params=params)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise UpstreamUnavailable from error
        rows = payload.get("markets") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise UpstreamUnavailable
        return rows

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
        bids = [level for level in result.bids if level.size > 0 and 0 <= level.price <= 1]
        asks = [level for level in result.asks if level.size > 0 and 0 <= level.price <= 1]
        bid = max((level.price for level in bids), default=None)
        ask = min((level.price for level in asks), default=None)
        return Book(bid, ask, result.timestamp,
                    sum((level.size for level in bids if level.price == bid), Decimal(0)) if bid is not None else None,
                    sum((level.size for level in asks if level.price == ask), Decimal(0)) if ask is not None else None)

    async def market_by_slug(self, slug: str) -> Market:
        return await self._sdk(self.client.get_market(slug=slug))

    async def order_books(self, asset_ids: tuple[str, str]) -> tuple[OrderBook, ...]:
        return await self._sdk(self.client.get_order_books(asset_ids=asset_ids))

    async def last_trade(self, asset_id: str) -> Decimal | None:
        trade = await self._sdk(self.client.get_last_trade_price(asset_id=asset_id))
        return trade.price if trade is not None else None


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
