import asyncio
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from operator import attrgetter
from os import environ
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from polymarket import Event, Market, OrderBookLevel

from .polymarket_source import PublicPolymarket, UpstreamUnavailable


LOGGER = logging.getLogger(__name__)
# HTTPX logs the full request URL, including any webhook token in the path.
_POSTING_WEBHOOK = ContextVar("posting_polymarket_webhook", default=False)
logging.getLogger("httpx").addFilter(lambda _: not _POSTING_WEBHOOK.get())
EVENT_LOOKBACK = timedelta(hours=1)
MAX_BOOK_AGE = timedelta(minutes=2)
POLL_SECONDS = 60
POST_TIMEOUT = 5
CLAIM_SECONDS = 30
MIN_SHARES = Decimal(10)
MIN_BUY_COST = Decimal(1)
FEE_PRECISION = Decimal("0.00001")


@dataclass(frozen=True)
class Fill:
    cost: Decimal
    fee: Decimal
    worst_ask: Decimal


def minimum_buy_shares(asks: list[OrderBookLevel]) -> Decimal | None:
    shares = Decimal(0)
    remaining_cost = MIN_BUY_COST
    for level in asks:
        level_cost = level.size * level.price
        if level_cost >= remaining_cost:
            return (shares + remaining_cost / level.price).to_integral_value(rounding=ROUND_CEILING)
        shares += level.size
        remaining_cost -= level_cost
    return None


def buy_fill(asks: list[OrderBookLevel], shares: Decimal, fee_rate: Decimal) -> Fill | None:
    remaining = shares
    cost = fee = Decimal(0)
    for level in asks:
        size = min(remaining, level.size)
        cost += size * level.price
        level_fee = size * fee_rate * level.price * (1 - level.price)
        fee += level_fee.quantize(FEE_PRECISION, rounding=ROUND_CEILING)
        remaining -= size
        if not remaining:
            return Fill(cost, fee, level.price)
    return None


class AlertHistory:
    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        self.path = path
        # An expired claim can be retried. NULL records a confirmed delivery.
        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS polymarket_alerts (
                    event_id TEXT PRIMARY KEY,
                    claim_until REAL
                )
            """)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def available(self, event_id: str, now: float) -> bool:
        with self.connect() as db:
            return db.execute("""
                SELECT 1 FROM polymarket_alerts
                WHERE event_id = ? AND (claim_until IS NULL OR claim_until > ?)
            """, (event_id, now)).fetchone() is None

    def claim(self, event_id: str, now: float) -> float | None:
        until = now + CLAIM_SECONDS
        with self.connect() as db:
            result = db.execute("""
                INSERT INTO polymarket_alerts VALUES (?, ?)
                ON CONFLICT(event_id) DO UPDATE SET claim_until = excluded.claim_until
                WHERE claim_until <= ?
            """, (event_id, until, now))
            return until if result.rowcount == 1 else None

    def delivered(self, event_id: str, until: float) -> None:
        with self.connect() as db:
            db.execute("""
                UPDATE polymarket_alerts SET claim_until = NULL WHERE event_id = ? AND claim_until = ?
            """, (event_id, until))


async def estimate_complete_set(
    source: PublicPolymarket, market: Market, now: Callable[[], datetime],
) -> dict[str, Any] | None:
    condition = market.condition_id
    state = market.state
    if not condition or not state.active or state.closed or state.archived or not state.accepting_orders:
        return None
    schedule = market.trading.fee_schedule
    if market.trading.fees_enabled is False:
        fee_rate = Decimal(0)
    elif market.trading.fees_enabled is True and schedule is not None and schedule.exponent == 1 and 0 <= schedule.rate <= 1:
        fee_rate = schedule.rate
    else:
        return None

    yes, no = market.outcomes.yes, market.outcomes.no
    if market.version == "v2":
        first, second = yes.position_id, no.position_id
    else:
        first, second = yes.token_id, no.token_id
    if not first or not second or first == second or yes.label == no.label:
        return None
    try:
        books = await source.order_books((first, second))
    except UpstreamUnavailable:
        LOGGER.debug("Polymarket order books unavailable for %s", condition)
        return None
    observed_at = now()
    oldest_book = observed_at - MAX_BOOK_AGE
    by_asset = {book.asset_id: book for book in books}
    if by_asset.keys() != {first, second} or len(books) != 2:
        return None
    if any(
        book.condition_id.lower() != condition.lower()
        or book.timestamp is None
        or book.timestamp.utcoffset() is None
        or not oldest_book <= book.timestamp <= observed_at
        for book in books
    ):
        return None

    shares = max(MIN_SHARES, *(book.min_order_size for book in books)).to_integral_value(rounding=ROUND_CEILING)
    priced_legs = []
    for asset, outcome in ((first, yes), (second, no)):
        asks = sorted(
            (level for level in by_asset[asset].asks if 0 < level.price < 1 and level.size > 0),
            key=attrgetter("price"),
        )
        minimum = minimum_buy_shares(asks)
        if minimum is None:
            return None
        shares = max(shares, minimum)
        priced_legs.append((asset, outcome, asks))

    cost = fees = Decimal(0)
    legs = []
    for asset, outcome, asks in priced_legs:
        fill = buy_fill(asks, shares, fee_rate)
        if fill is None or fill.cost < MIN_BUY_COST:
            return None
        cost += fill.cost
        fees += fill.fee
        legs.append({
            "outcome": outcome.label,
            "assetId": asset,
            "averageAsk": format(fill.cost / shares, "f"),
            "worstAsk": format(fill.worst_ask, "f"),
            "askCost": format(fill.cost, "f"),
            "estimatedFee": format(fill.fee, "f"),
        })
    net = shares - cost - fees
    if net <= 0:
        return None
    return {
        "conditionId": condition,
        "marketQuestion": market.question,
        "observedAt": observed_at.isoformat(),
        "sharesPerOutcome": format(shares, "f"),
        "estimatedPayout": format(shares, "f"),
        "askCost": format(cost, "f"),
        "takerFeeRate": format(fee_rate, "f"),
        "estimatedFees": format(fees, "f"),
        "estimatedNetProfit": format(net, "f"),
        "legs": legs,
    }


class OpportunityMonitor:
    def __init__(
        self,
        source: PublicPolymarket,
        history: AlertHistory,
        client: httpx.AsyncClient,
        webhook: httpx.URL,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.source = source
        self.history = history
        self.client = client
        self.webhook = webhook
        self.now = now

    async def run(self) -> None:
        while True:
            try:
                await self.scan()
            except (UpstreamUnavailable, sqlite3.Error):
                LOGGER.warning("Polymarket opportunity scan failed", exc_info=True)
            await asyncio.sleep(POLL_SECONDS)

    async def scan(self) -> None:
        started = self.now()
        cutoff = started - EVENT_LOOKBACK
        async for event in self.source.events_by_creation():
            created = event.created_at
            if created is None or created.utcoffset() is None:
                continue
            if created < cutoff:
                break
            if not event.id or created > started or event.state.closed or event.state.archived:
                continue
            if not await asyncio.to_thread(self.history.available, event.id, self.now().timestamp()):
                continue
            for market in event.markets:
                signal = await self._estimate(market)
                if signal is not None:
                    await self._notify(event, created, signal)
                    break

    async def _estimate(self, market: Market) -> dict[str, Any] | None:
        return await estimate_complete_set(self.source, market, self.now)

    async def _notify(self, event: Event, created: datetime, signal: dict[str, Any]) -> None:
        until = await asyncio.to_thread(self.history.claim, event.id, self.now().timestamp())
        if until is None:
            return
        payload = {
            "strategy": "binary_complete_set",
            "eventId": event.id,
            "eventTitle": event.title,
            "eventUrl": f"https://polymarket.com/event/{quote(event.slug, safe='')}" if event.slug else None,
            "eventCreatedAt": created.isoformat(),
            **signal,
        }
        token = _POSTING_WEBHOOK.set(True)
        try:
            async with asyncio.timeout(POST_TIMEOUT):
                response = await self.client.post(
                    self.webhook, json=payload, headers={"Idempotency-Key": f"polymarket-event-{event.id}"},
                )
                response.raise_for_status()
        except (httpx.HTTPError, TimeoutError):
            LOGGER.warning("Polymarket opportunity notification failed for event %s", event.id)
        else:
            await asyncio.to_thread(self.history.delivered, event.id, until)
        finally:
            _POSTING_WEBHOOK.reset(token)


@asynccontextmanager
async def watch_opportunities(source: PublicPolymarket, url: str = ""):
    url = url or environ.get("RICHMAN_POLYMARKET_WEBHOOK_URL", "").strip()
    if not url:
        yield
        return

    try:
        webhook = httpx.URL(url)
    except httpx.InvalidURL:
        raise ValueError("RICHMAN_POLYMARKET_WEBHOOK_URL must be an HTTP(S) URL") from None
    if webhook.scheme not in {"http", "https"} or not webhook.host:
        raise ValueError("RICHMAN_POLYMARKET_WEBHOOK_URL must be an HTTP(S) URL")
    path = Path(environ.get("RICHMAN_POLYMARKET_ALERTS_DB") or Path.home() / ".cache/richman/polymarket-alerts.sqlite3")
    history = AlertHistory(path.expanduser())
    async with httpx.AsyncClient(timeout=POST_TIMEOUT) as client:
        task = asyncio.create_task(OpportunityMonitor(source, history, client, webhook).run())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
