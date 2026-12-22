"""Opt-in latest-price sampling. Daily close rules stay bound to published reports."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .market import LIVE_QUOTE_MAX_AGE, equity_window
from .models import ExtendedQuote, LatestQuote
from .research_alerts import AlertRule, record_alert

if TYPE_CHECKING:
    from .research import ResearchEngine


LOGGER = logging.getLogger(__name__)
QuoteReader = Callable[[str], Awaitable[LatestQuote | None]]
_ACTIVE = "SELECT data FROM research_alert WHERE kind = 'quote' AND enabled = 1"


class QuoteCheck(BaseModel):
    checked: int = 0
    triggered: int = 0
    closed: int = 0
    unavailable: int = 0
    unchanged: int = 0


class QuoteAlerts:
    def __init__(self, engine: "ResearchEngine", read: QuoteReader | None):
        self.engine = engine
        self.read = read
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self.read is not None and self.engine.integrations.values.get("quoteAlertsEnabled") == "1"

    def _pending(self) -> dict[str, str]:
        with self.engine.store.connect() as db:
            rules = (AlertRule.model_validate_json(data) for data, in db.execute(_ACTIVE))
            return {rule.id: rule.instrumentId for rule in rules if rule.instrumentId}

    async def _fetch(self, key: str, limit: asyncio.Semaphore) -> LatestQuote | None:
        async with limit:
            if not self.enabled or self.read is None:
                return None
            try:
                async with asyncio.timeout(12):
                    return await self.read(key)
            except Exception:
                # A failed provider must not suppress checks of the remaining symbols.
                LOGGER.warning("Price alert quote unavailable for %s", key)
                return None

    def _commit(self, pending: dict[str, str], prices: dict[str, LatestQuote | None], now: datetime) -> QuoteCheck:
        result = QuoteCheck()
        window = equity_window(now)
        with self.engine.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # A rule may have been paused or deleted while providers were busy.
            if not self.enabled:
                return result
            for data, in db.execute(_ACTIVE).fetchall():
                rule = AlertRule.model_validate_json(data)
                key = pending.get(rule.id)
                if not key or rule.createdAt > now or (rule.lastCheckedAt and now < rule.lastCheckedAt):
                    continue
                instrument = self.engine.instruments.get(key)
                price = prices.get(key)
                equity = instrument and instrument.assetClass == "equity"
                if equity and window.phase != "intraday":
                    if rule.lastStatus != "closed":
                        record_alert(db, rule, now, "closed")
                    result.closed += 1
                elif not instrument or not price or isinstance(price, ExtendedQuote) or price.source == "demo":
                    record_alert(db, rule, now, "unavailable")
                    result.unavailable += 1
                elif (not timedelta(0) <= now - price.asOf <= LIVE_QUOTE_MAX_AGE
                      or (equity and not window.opens <= price.asOf < window.closes)
                      or (rule.lastQuoteAt and price.asOf < rule.lastQuoteAt)):
                    record_alert(db, rule, now, "stale", source=price.source)
                    result.unavailable += 1
                elif price.asOf == rule.lastQuoteAt:
                    # Replayed or conflicting trades at one timestamp cannot rearm a rule.
                    result.unchanged += 1
                else:
                    met = price.price >= rule.threshold if rule.comparison == "gte" else price.price <= rule.threshold
                    unit = instrument.quote or instrument.currency
                    triggered = record_alert(
                        db, rule, now, "matched" if met else "waiting", source=price.source, quote_at=price.asOf,
                        observation=f"{price.asOf:%Y-%m-%d %H:%M:%S UTC} · {price.price:,.10g} {unit}",
                    )
                    result.checked += 1
                    result.triggered += int(triggered)
        return result

    async def check(self) -> QuoteCheck | None:
        if self._lock.locked() or not self.enabled:
            return None
        async with self._lock:
            pending = await run_in_threadpool(self._pending)
            if not pending:
                return QuoteCheck()
            opened = equity_window(self.engine.now()).phase == "intraday"
            keys = [key for key in dict.fromkeys(pending.values())
                    if (asset := self.engine.instruments.get(key)) and (opened or asset.assetClass == "crypto")]
            limit = asyncio.Semaphore(4)
            prices = await asyncio.gather(*(self._fetch(key, limit) for key in keys))
            return await run_in_threadpool(self._commit, pending, dict(zip(keys, prices, strict=True)), self.engine.now())

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                LOGGER.exception("Latest-price alert check failed")
            await asyncio.sleep(60)
