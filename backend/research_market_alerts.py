"""Rolling Polymarket midpoint changes, independent of scheduled reports."""

import asyncio
from datetime import datetime, timedelta
import logging
from sqlite3 import Connection
from typing import TYPE_CHECKING

from fastapi.concurrency import run_in_threadpool

from .polymarket import PredictionDetail, PredictionMarkets
from .research_alerts import AlertRule, record_alert
from .research_analysis import QUOTE_MAX_AGE, probability_mark
from .research_quote_alerts import QuoteCheck

if TYPE_CHECKING:
    from .research import ResearchEngine


LOGGER = logging.getLogger(__name__)
_ACTIVE = "SELECT data FROM research_alert WHERE kind = 'probability_move' AND enabled = 1"


def observe_move(db: Connection, rule: AlertRule, detail: PredictionDetail | None, now: datetime, result: QuoteCheck) -> None:
    if rule.createdAt > now or (rule.lastCheckedAt and rule.lastCheckedAt > now):
        return
    if detail and detail.conditionId == rule.conditionId and (
        detail.tradingStatus == "closed" or detail.resolutionStatus == "settled"
        or (detail.marketEndUtc is not None and detail.marketEndUtc <= now)
    ):
        rule.enabled = False
        record_alert(db, rule, now, "closed", source=detail.source)
        db.execute("UPDATE research_alert SET enabled = 0 WHERE id = ?", (rule.id,))
        db.execute("DELETE FROM market_alert_sample WHERE rule_id = ?", (rule.id,))
        result.closed += 1
        return

    reading = None
    if (detail and detail.source == "polymarket" and detail.conditionId == rule.conditionId
            and detail.tradingStatus == "open" and rule.outcome in detail.outcomeLabels):
        reading = probability_mark(detail, rule.outcome, now)
    mark = reading[0] if reading else None
    if not mark or not mark.asOf or mark.quality != "midpoint" or not timedelta(0) <= now - mark.asOf <= QUOTE_MAX_AGE:
        record_alert(db, rule, now, "stale" if mark and mark.status == "stale" else "unavailable",
                     source=detail.source if detail else None)
        result.unavailable += 1
        return
    if rule.lastQuoteAt and mark.asOf <= rule.lastQuoteAt:
        result.unchanged += 1
        return

    stamp = mark.asOf.timestamp()
    db.execute("DELETE FROM market_alert_sample WHERE rule_id = ? AND stamp < ?",
               (rule.id, stamp - rule.windowMinutes * 60))
    baseline = db.execute("SELECT value FROM market_alert_sample WHERE rule_id = ? ORDER BY stamp LIMIT 1",
                          (rule.id,)).fetchone()
    delta = round(mark.value - baseline[0], 10) if baseline else 0
    limit = round(rule.threshold * 100, 10)
    up = delta >= limit and rule.comparison != "lte"
    down = delta <= -limit and rule.comparison != "gte"
    direction = 1 if up else -1 if down else 0
    if direction:
        previous = db.execute("SELECT direction FROM market_alert_sample WHERE rule_id = ? ORDER BY stamp DESC LIMIT 1",
                              (rule.id,)).fetchone()
        if previous and previous[0] == -direction:
            db.execute("UPDATE research_alert SET matched = 0 WHERE id = ?", (rule.id,))
    db.execute("INSERT INTO market_alert_sample VALUES (?, ?, ?, ?)", (rule.id, stamp, mark.value, direction))
    change = f"{baseline[0]:.2f}% → {mark.value:.2f}%（{delta:+.2f} 个百分点）" if baseline else f"基准 {mark.value:.2f}%"
    triggered = record_alert(db, rule, now, "matched" if direction else "waiting", source=mark.source,
                             quote_at=mark.asOf, observation=f"{mark.asOf:%H:%M:%S UTC} · {change}")
    result.checked += 1
    result.triggered += int(triggered)


class MarketAlerts:
    def __init__(self, engine: "ResearchEngine"):
        self.engine = engine
        self.lock = asyncio.Lock()

    def _pending(self):
        with self.engine.store.connect() as db:
            rules = (AlertRule.model_validate_json(row[0]) for row in db.execute(_ACTIVE))
            return {rule.id: (rule.conditionId, rule.outcome) for rule in rules}

    def _commit(self, pending, observations) -> QuoteCheck:
        result = QuoteCheck()
        with self.engine.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self.engine.now()
            for data, in db.execute(_ACTIVE).fetchall():
                rule = AlertRule.model_validate_json(data)
                if rule.id in pending:
                    observe_move(db, rule, observations[pending[rule.id]], now, result)
        return result

    async def check(self, markets: PredictionMarkets) -> QuoteCheck | None:
        if self.lock.locked():
            return None
        async with self.lock:
            pending = await run_in_threadpool(self._pending)
            if not pending:
                return QuoteCheck()
            limit = asyncio.Semaphore(4)

            async def fetch(condition: str, outcome: str):
                async with limit:
                    try:
                        async with asyncio.timeout(10):
                            return await markets.probability_detail(condition, outcome)
                    except Exception:
                        LOGGER.warning("Market alert quote unavailable for %s", condition)
                        return None

            keys = list(dict.fromkeys(pending.values()))
            values = await asyncio.gather(*(fetch(*key) for key in keys))
            return await run_in_threadpool(self._commit, pending, dict(zip(keys, values, strict=True)))

    async def run(self, markets: PredictionMarkets) -> None:
        while True:
            try:
                await self.check(markets)
            except Exception:
                LOGGER.exception("Polymarket alert check failed")
            await asyncio.sleep(60)
