"""Local 30-day taker cash archive. Missing intervals are intentionally absent."""

from datetime import UTC, datetime, timedelta
from sqlite3 import Connection
from typing import Literal

from pydantic import BaseModel

from .models import UtcDatetime
from .polymarket_activity import TradeSample, Wallet, fixture

SCHEMA = """
CREATE TABLE IF NOT EXISTS wallet_sync (
    wallet TEXT PRIMARY KEY, synced REAL, oldest REAL, snapshot REAL, cutoff REAL, cursor TEXT,
    failed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS market_live_buy (
    id TEXT PRIMARY KEY, wallet TEXT NOT NULL, stamp REAL NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS market_live_buy_time ON market_live_buy(stamp);
CREATE TABLE IF NOT EXISTS consensus_active (
    rule_id TEXT NOT NULL REFERENCES research_alert(id) ON DELETE CASCADE,
    market TEXT NOT NULL, outcome INTEGER NOT NULL, expiry REAL NOT NULL,
    PRIMARY KEY(rule_id,market,outcome)
);
CREATE TABLE IF NOT EXISTS market_cash (
    id TEXT PRIMARY KEY, stamp INTEGER NOT NULL, market TEXT NOT NULL, wallet TEXT NOT NULL,
    outcome INTEGER NOT NULL, cash REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS market_cash_time ON market_cash(stamp);
CREATE INDEX IF NOT EXISTS market_cash_wallet ON market_cash(wallet, stamp);
CREATE INDEX IF NOT EXISTS market_cash_market ON market_cash(market, stamp);
CREATE TABLE IF NOT EXISTS market_wallet (
    source TEXT NOT NULL, wallet TEXT NOT NULL, name TEXT NOT NULL, since REAL NOT NULL,
    PRIMARY KEY(source, wallet)
);
"""


class FlowBucket(BaseModel):
    start: UtcDatetime
    count: int
    buyAmount: float
    sellAmount: float
    netBuy: float
    cumulative: float


class FlowHistory(BaseModel):
    source: Literal["demo", "polymarket"]
    asOf: UtcDatetime
    intervalMinutes: int
    windowMinutes: int
    firstTrade: UtcDatetime | None
    lastTrade: UtcDatetime | None
    buckets: list[FlowBucket]


class Watch(BaseModel):
    wallet: Wallet
    name: str
    since: UtcDatetime
    lastTrade: UtcDatetime | None
    syncStatus: Literal["pending", "running", "complete", "retrying", "demo"]
    oldestTrade: UtcDatetime | None
    count24h: int
    net24h: float


def insert_trades(db: Connection, sample: TradeSample) -> None:
    if sample.source != "polymarket":
        return
    db.executemany("INSERT OR IGNORE INTO market_cash VALUES (?,?,?,?,?,?)", (
        (row.id, int(row.tradedAt.timestamp()), row.conditionId, row.wallet, row.outcomeIndex,
         row.amount if row.side == "BUY" else -row.amount) for row in sample.trades
    ))


def archive(store, page: TradeSample) -> None:
    if not store.read_only:
        with store.connect() as db:
            insert_trades(db, page)
            db.execute("DELETE FROM market_cash WHERE stamp < ?", (page.asOf.timestamp() - 30 * 86400,))


def utc(stamp):
    return datetime.fromtimestamp(stamp, UTC) if stamp is not None else None


def watches(store, source: str, now: datetime) -> list[Watch]:
    with store.connect() as db:
        records = db.execute("""
            SELECT w.wallet, w.name, w.since, max(c.stamp), count(c.id), coalesce(sum(c.cash), 0)
            FROM market_wallet w LEFT JOIN market_cash c ON w.source='polymarket' AND c.wallet=w.wallet
                AND c.stamp BETWEEN ? AND ?
            WHERE w.source=? GROUP BY w.wallet ORDER BY w.since DESC
        """, (now.timestamp() - 86400, now.timestamp(), source)).fetchall()
        progress = {wallet: (oldest, "retrying" if failed else "running" if cursor else "complete")
                    for wallet, oldest, cursor, failed in db.execute("SELECT wallet,oldest,cursor,failed FROM wallet_sync")}
    result = []
    for wallet, name, since, last, count, net in records:
        oldest, status = progress.get(wallet, (None, "pending"))
        if source == "demo":
            trades = fixture(now, None, 0, wallet).trades
            last = trades[0].tradedAt.timestamp() if trades else None
            count = len(trades)
            oldest, status = None, "demo"
            net = sum(t.amount if t.side == "BUY" else -t.amount for t in trades)
        result.append(Watch(wallet=wallet, name=name, since=utc(since), lastTrade=utc(last),
                            count24h=count, net24h=round(net, 6), syncStatus=status, oldestTrade=utc(oldest)))
    return result


def history(store, source: str, now: datetime, minutes: int, minimum: int, condition: str | None,
            wallet: str | None, outcome: int | None) -> FlowHistory:
    interval = next(step for step in (1, 5, 15, 60, 240, 720, 1440) if minutes <= step * 48)
    seconds = interval * 60
    start = now - timedelta(minutes=minutes)
    if source == "demo":
        groups = {}
        for trade in fixture(now, condition, minimum, wallet).trades:
            if trade.tradedAt < start or outcome is not None and trade.outcomeIndex != outcome:
                continue
            stamp = int(trade.tradedAt.timestamp())
            bucket = stamp // seconds * seconds
            row = groups.setdefault(bucket, [bucket, 0, 0, 0, stamp, stamp])
            row[1] += 1
            row[2 if trade.side == "BUY" else 3] += trade.amount
            row[4] = stamp
        rows = sorted(groups.values())
    else:
        filters = ["stamp BETWEEN ? AND ?", "abs(cash) >= ?"]
        args = [start.timestamp(), now.timestamp(), minimum]
        for column, value in (("market", condition), ("wallet", wallet), ("outcome", outcome)):
            if value is not None:
                filters.append(column + " = ?")
                args.append(value)
        with store.connect() as db:
            rows = db.execute("""
                SELECT (stamp / ?) * ?, count(*), sum(max(cash, 0)), sum(max(-cash, 0)), min(stamp), max(stamp)
                FROM market_cash WHERE """ + " AND ".join(filters) + " GROUP BY 1 ORDER BY 1",
                [seconds, seconds, *args]).fetchall()
    buckets = []
    total = 0
    for stamp, count, buy, sell, _, _ in rows:
        net = round(buy - sell, 6)
        total = round(total + net, 6)
        buckets.append(FlowBucket(start=utc(stamp), count=count, buyAmount=round(buy, 6),
                                  sellAmount=round(sell, 6), netBuy=net, cumulative=total))
    return FlowHistory(source=source, asOf=now, intervalMinutes=interval, windowMinutes=minutes,
                       firstTrade=utc(rows[0][4]) if rows else None, lastTrade=utc(rows[-1][5]) if rows else None,
                       buckets=buckets)
