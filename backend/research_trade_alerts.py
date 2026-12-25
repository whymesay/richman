"""Collect watched taker fills and dispatch each new qualifying trade once per rule."""

import asyncio
from datetime import timedelta
import logging

from fastapi.concurrency import run_in_threadpool

from .polymarket_activity import read_sample
from .polymarket_archive import insert_trades, utc
from .polymarket_consensus import observe_buys
from .research_alerts import AlertRule, record_alert
from .research_quote_alerts import QuoteCheck

LOGGER = logging.getLogger(__name__)
ACTIVE = "SELECT data FROM research_alert WHERE kind='large_trade' AND enabled=1"


def describe(trade):
    side = "买入" if trade.side == "BUY" else "卖出"
    return (f"{side} {trade.outcome[:32]} ${trade.amount:,.2f} @ {trade.price:.2%} · "
            f"{trade.wallet[:8]}…{trade.wallet[-4:]} · {trade.tradedAt:%H:%M:%S UTC} · {trade.question[:100]}")


class TradeAlerts:
    def __init__(self, engine):
        self.engine = engine
        self.lock = asyncio.Lock()
        self.previous = {}
        self.backlog = {}

    def _scopes(self):
        scopes = {}
        with self.engine.store.connect() as db:
            for wallet, synced, snapshot, cutoff, cursor in db.execute("""
                SELECT w.wallet, s.synced, s.snapshot, s.cutoff, s.cursor
                FROM market_wallet w LEFT JOIN wallet_sync s ON s.wallet=w.wallet
                WHERE w.source='polymarket'
            """):
                scopes[None, wallet] = 0
                key = (None, wallet, 0)
                if synced:
                    self.previous[key] = utc(synced)
                else:
                    self.previous.pop(key, None)
                if cursor:
                    self.backlog[key] = utc(snapshot), utc(cutoff), cursor
                else:
                    self.backlog.pop(key, None)
            for raw, in db.execute(ACTIVE):
                rule = AlertRule.model_validate_json(raw)
                key = rule.conditionId, rule.wallet
                scopes[key] = min(scopes.get(key, rule.threshold), int(rule.threshold))
        return scopes

    def _commit(self, key, minimum, pages, checkpoint=None, failed=False, reset=False):
        result = QuoteCheck()
        now = self.engine.now()
        fills = {row.id: row for page in pages for row in page.trades} if pages else {}
        fresh = sorted((row for row in fills.values() if now - timedelta(minutes=15) <= row.tradedAt <= now),
                       key=lambda row: row.tradedAt)
        with self.engine.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not minimum and db.execute(
                "SELECT 1 FROM market_wallet WHERE wallet=? AND source='polymarket'", (key[1],)
            ).fetchone():
                observe_buys(db, pages[:1], now)
                if checkpoint:
                    synced, pending = checkpoint
                    snapshot, cutoff, cursor = pending or (None, None, None)
                    oldest = min((t.tradedAt.timestamp() for t in fills.values()
                                  if t.tradedAt >= now - timedelta(days=30)), default=None)
                    db.execute("""
                        INSERT INTO wallet_sync VALUES (?,?,?,?,?,?,0)
                        ON CONFLICT(wallet) DO UPDATE SET synced=excluded.synced, snapshot=excluded.snapshot,
                        cutoff=excluded.cutoff, cursor=excluded.cursor, failed=0,
                        oldest=CASE WHEN wallet_sync.oldest IS NULL OR wallet_sync.oldest<?
                                    THEN excluded.oldest ELSE min(wallet_sync.oldest,
                                         coalesce(excluded.oldest,wallet_sync.oldest)) END
                    """, (key[1], synced.timestamp(), oldest, snapshot and snapshot.timestamp(),
                          cutoff and cutoff.timestamp(), cursor, now.timestamp() - 30 * 86400))
                if failed:
                    if reset:
                        db.execute("DELETE FROM wallet_sync WHERE wallet=?", (key[1],))
                    db.execute("""INSERT INTO wallet_sync(wallet, failed) VALUES (?,1)
                                  ON CONFLICT(wallet) DO UPDATE SET failed=1""", (key[1],))
            if pages:
                for page in pages:
                    insert_trades(db, page)
                db.execute("DELETE FROM market_cash WHERE stamp < ?", (now.timestamp() - 30 * 86400,))
            # Re-read after network I/O to honor pauses, deletion and re-enabling.
            for raw, in db.execute(ACTIVE).fetchall():
                rule = AlertRule.model_validate_json(raw)
                if key != (rule.conditionId, rule.wallet) or rule.threshold < minimum:
                    continue
                if not pages:
                    record_alert(db, rule, now, "unavailable")
                    result.unavailable += 1
                    continue
                result.checked += 1
                since = rule.monitorSince or rule.createdAt
                matches = [row for row in fresh if row.tradedAt > since and row.amount >= rule.threshold
                           and (not rule.side or rule.side == row.side)
                           and (not rule.wallet or rule.wallet == row.wallet)
                           and (not rule.conditionId or rule.conditionId == row.conditionId)]
                if not matches:
                    record_alert(db, rule, now, "waiting", source="polymarket")
                for trade in matches:
                    result.triggered += int(record_alert(db, rule, now, "matched", source="polymarket",
                                                        observation=describe(trade), trade=trade, quote_at=trade.tradedAt))
        return result

    async def check(self, markets):
        if self.lock.locked():
            return None
        async with self.lock:
            scopes = await run_in_threadpool(self._scopes)
            active = {(*key, amount) for key, amount in scopes.items()}
            for cache in (self.previous, self.backlog):
                for scope in cache.keys() - active:
                    del cache[scope]
            limit = asyncio.Semaphore(4)

            async def poll(key, minimum):
                condition, wallet = key
                scope = (*key, minimum)
                async with limit:
                    now = self.engine.now()
                    # Keep the live head separate from older pages resumed after a restart.
                    horizon = now - (timedelta(days=30) if not minimum else timedelta(minutes=15))
                    since = max(self.previous.get(scope, horizon) - timedelta(seconds=90), horizon)
                    pages = []
                    pending = self.backlog.get(scope)
                    continuation = None
                    bookmark = None

                    async def scan(as_of, cutoff, cursor, budget):
                        nonlocal bookmark
                        for _ in range(budget):
                            bookmark = (as_of, cutoff, cursor) if cursor else None
                            page = await read_sample(source, as_of, condition, minimum, wallet, cursor)
                            pages.append(page)
                            if not page.nextCursor or page.trades and page.trades[-1].tradedAt < cutoff:
                                return None
                            cursor = page.nextCursor
                        return as_of, cutoff, cursor

                    try:
                        source = markets.directory_vendor().source
                        if source.name != "polymarket":
                            return QuoteCheck()
                        async with asyncio.timeout(20):
                            # Always check new fills first. Resume deep wallet history across cycles.
                            continuation = await scan(now, since, None, 10)
                            if pending and not continuation:
                                snapshot, cutoff, cursor = pending
                                continuation = await scan(snapshot, max(cutoff, horizon), cursor, 10)
                            elif pending and continuation:
                                # Even if the live head spans ten pages, retain the original lower bound.
                                continuation = (now, max(horizon, min(since, pending[1])), continuation[2])
                    except Exception as error:
                        LOGGER.warning("Polymarket trade scan incomplete")
                        # Preserve the first unread page on timeouts. Only discard an invalid cursor.
                        reset = bool(bookmark and getattr(error.__cause__, "status", None) in (400, 410))
                        if bookmark and pending:
                            bookmark = (bookmark[0], max(horizon, min(bookmark[1], pending[1])), bookmark[2])
                        checkpoint = (now, bookmark) if bookmark and pages and not reset else None
                        return await run_in_threadpool(self._commit, key, minimum, pages, checkpoint, True, reset)
                    result = await run_in_threadpool(self._commit, key, minimum, pages, (now, continuation))
                    self.previous[scope] = now
                    if continuation:
                        self.backlog[scope] = continuation
                    else:
                        self.backlog.pop(scope, None)
                    return result

            checks = await asyncio.gather(*(poll(key, minimum) for key, minimum in scopes.items()))
            return QuoteCheck(checked=sum(c.checked for c in checks), triggered=sum(c.triggered for c in checks),
                              unavailable=sum(c.unavailable for c in checks))

    async def run(self, markets):
        while True:
            try:
                await self.check(markets)
            except Exception:
                LOGGER.exception("Polymarket trade monitoring failed")
            await asyncio.sleep(30)
