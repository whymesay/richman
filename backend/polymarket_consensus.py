"""Rolling agreement among watched takers. Only live observations enter this stream."""

import asyncio
from datetime import timedelta
import logging
from typing import Literal

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .models import UtcDatetime
from .polymarket_activity import MarketTrade, Wallet, fixture, read_sample
from .polymarket_archive import insert_trades
from .research_alerts import AlertRule, record_alert
from .research_quote_alerts import QuoteCheck

LOGGER = logging.getLogger(__name__)
ACTIVE = "SELECT data FROM research_alert WHERE kind='wallet_consensus' AND enabled=1"


class Buyer(BaseModel):
    wallet: Wallet
    name: str
    amount: float
    lastBuy: UtcDatetime


class ConsensusSignal(BaseModel):
    conditionId: str
    question: str
    outcome: str
    outcomeIndex: int
    amount: float
    lastBuy: UtcDatetime
    buyers: list[Buyer]


class ConsensusBoard(BaseModel):
    source: Literal["demo", "polymarket"]
    asOf: UtcDatetime
    watchCount: int
    signals: list[ConsensusSignal]


def grouped(fills, names, since, minimum, count):
    groups, latest = {}, {}
    for trade in fills:
        if (trade.wallet not in names or trade.side != "BUY" or trade.amount < minimum
                or trade.tradedAt <= since):
            continue
        key = trade.conditionId, trade.outcomeIndex
        if key not in latest or trade.tradedAt > latest[key].tradedAt:
            latest[key] = trade
        buyers = groups.setdefault(key, {})
        if trade.wallet not in buyers:
            buyers[trade.wallet] = Buyer(wallet=trade.wallet, name=names[trade.wallet], amount=0, lastBuy=trade.tradedAt)
        buyer = buyers[trade.wallet]
        buyer.amount = round(buyer.amount + trade.amount, 6)
        buyer.lastBuy = max(buyer.lastBuy, trade.tradedAt)
    result = []
    for key, items in groups.items():
        if len(items) < count:
            continue
        row = latest[key]
        buyers = sorted(items.values(), key=lambda item: item.lastBuy, reverse=True)
        result.append(ConsensusSignal(conditionId=row.conditionId, question=row.question, outcome=row.outcome,
                                      outcomeIndex=row.outcomeIndex, buyers=buyers, lastBuy=buyers[0].lastBuy,
                                      amount=round(sum(b.amount for b in buyers), 6)))
    return sorted(result, key=lambda item: item.lastBuy, reverse=True)


def observations(db, now, source):
    names = dict(db.execute("SELECT wallet,name FROM market_wallet WHERE source=?", (source,)))
    if source == "demo":
        return names, fixture(now, None, 0, None).trades
    rows = db.execute("""
        SELECT b.data FROM market_live_buy b JOIN market_wallet w ON w.wallet=b.wallet
        WHERE w.source='polymarket' AND b.stamp>w.since AND b.stamp>? AND b.stamp<=?
    """, (now.timestamp() - 3600, now.timestamp()))
    return names, [MarketTrade.model_validate_json(raw) for raw, in rows]


def board(store, source, now, minutes, minimum, count):
    with store.connect() as db:
        names, fills = observations(db, now, source)
    signals = grouped(fills, names, now - timedelta(minutes=minutes), minimum, count)
    return ConsensusBoard(source=source, asOf=now, watchCount=len(names), signals=signals)


def observe_buys(db, pages, now):
    db.execute("DELETE FROM market_live_buy WHERE stamp <= ?", (now.timestamp() - 3600,))
    db.executemany("INSERT OR IGNORE INTO market_live_buy VALUES (?,?,?,?)", (
        (t.id, t.wallet, t.tradedAt.timestamp(), t.model_dump_json())
        for page in pages if page.source == "polymarket" for t in page.trades
        if t.side == "BUY" and now - timedelta(hours=1) < t.tradedAt <= now
    ))


def evaluate(db, now, failed=False):
    result = QuoteCheck()
    names, fills = observations(db, now, "polymarket")
    for raw, in db.execute(ACTIVE).fetchall():
        rule = AlertRule.model_validate_json(raw)
        window = timedelta(minutes=rule.windowMinutes)
        since = max(rule.monitorSince or rule.createdAt, now - window)
        signals = grouped(fills, names, since, rule.threshold, rule.minWallets)
        latched = {(market, outcome): expiry for market, outcome, expiry in db.execute(
            "SELECT market,outcome,expiry FROM consensus_active WHERE rule_id=?", (rule.id,))}
        db.execute("DELETE FROM consensus_active WHERE rule_id=?", (rule.id,))
        if not signals:
            record_alert(db, rule, now, "unavailable" if failed else "waiting", source="polymarket")
        for signal in reversed(signals):
            key = signal.conditionId, signal.outcomeIndex
            # The Nth most recent distinct buyer determines when this group drops below quorum.
            expiry = (signal.buyers[rule.minWallets - 1].lastBuy + window).timestamp()
            db.execute("INSERT INTO consensus_active VALUES (?,?,?,?)", (rule.id, *key, expiry))
            if latched.get(key, 0) > now.timestamp():
                continue
            description = (f"{len(signal.buyers)} 个钱包买入 {signal.outcome[:36]} · "
                           f"${signal.amount:,.2f} · {signal.question[:110]}")
            marker = f"{signal.conditionId}:{signal.outcomeIndex}:{signal.lastBuy.isoformat()}"
            result.triggered += int(record_alert(
                db, rule, now, "matched", source="polymarket", observation=description, quote_at=signal.lastBuy,
                signal_market=signal.conditionId, signal_id=marker))
        if signals and rule.lastCheckedAt != now:
            db.execute("UPDATE research_alert SET data=? WHERE id=?",
                       (rule.model_copy(update={"lastCheckedAt": now}).model_dump_json(), rule.id))
        if failed:
            result.unavailable += 1
        else:
            result.checked += 1
    return result


class ConsensusMonitor:
    def __init__(self, engine):
        self.engine = engine
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()

    def _targets(self):
        with self.engine.store.connect() as db:
            if not db.execute(ACTIVE).fetchone():
                return []
            return [wallet for wallet, in db.execute("SELECT wallet FROM market_wallet WHERE source='polymarket'")]

    def _save(self, samples):
        now = self.engine.now()
        pages = [page for page in samples if page is not None]
        with self.engine.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for page in pages:
                insert_trades(db, page)
            observe_buys(db, pages, now)
            return evaluate(db, now, len(pages) != len(samples))

    async def check(self, markets):
        if self.lock.locked():
            return QuoteCheck()
        async with self.lock:
            targets = await run_in_threadpool(self._targets)
            if not targets:
                return QuoteCheck()
            source = markets.directory_vendor().source
            if source.name != "polymarket":
                return QuoteCheck()
            limit = asyncio.Semaphore(6)

            async def read(wallet):
                async with limit:
                    try:
                        return await read_sample(source, self.engine.now(), None, 0, wallet, None)
                    except Exception:
                        LOGGER.warning("Wallet consensus feed unavailable")
                        return None

            samples = await asyncio.gather(*(read(wallet) for wallet in targets))
            result = await run_in_threadpool(self._save, samples)
            if result.triggered:
                self.wake.set()
            return result

    async def run(self, markets):
        while True:
            try:
                await self.check(markets)
            except Exception:
                LOGGER.exception("Consensus scan failed")
            await asyncio.sleep(5)
