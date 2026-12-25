"""Local alert rules. Research observations and their alerts commit together."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from sqlite3 import Connection
from time import perf_counter
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, FiniteFloat, StrictBool

from .market import NEW_YORK
from .models import Overview, SourceMeta, UtcDatetime
from .polymarket import PredictionDetail, PredictionMarkets
from .polymarket_activity import MarketTrade, Wallet
from .polymarket_source import UpstreamUnavailable
from .research_analysis import MACRO_NAMES, QUOTE_MAX_AGE, probability_mark
from .research_earnings_archive import EarningsCalendar
from .research_models import ConditionId, EvidenceItem, Input, InstrumentId, MarketMark, ResearchReport, Text

if TYPE_CHECKING:
    from .research_store import ResearchStore


ALERT_SCHEMA = """
CREATE TABLE IF NOT EXISTS research_alert (
    id TEXT PRIMARY KEY, enabled INTEGER NOT NULL, kind TEXT NOT NULL, matched INTEGER NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS market_push_subscription (
    id TEXT PRIMARY KEY, data TEXT NOT NULL, failed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS market_push_queue (
    device TEXT NOT NULL REFERENCES market_push_subscription(id) ON DELETE CASCADE,
    hit TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL, due REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(device, hit)
);
CREATE TABLE IF NOT EXISTS market_alert_sample (
    rule_id TEXT NOT NULL REFERENCES research_alert(id) ON DELETE CASCADE,
    stamp REAL NOT NULL, value REAL NOT NULL, direction INTEGER NOT NULL,
    PRIMARY KEY(rule_id, stamp)
);
CREATE TABLE IF NOT EXISTS research_alert_hit (
    sequence INTEGER PRIMARY KEY, rule_id TEXT NOT NULL, observation_id TEXT NOT NULL, data TEXT NOT NULL,
    UNIQUE(rule_id, observation_id)
);
"""

AlertKind = Literal["quote", "price", "volume", "earnings", "macro", "probability", "probability_move", "large_trade", "wallet_consensus"]
AlertStatus = Literal["closed", "pending", "waiting", "matched", "unavailable", "stale"]


class AlertDraft(Input):
    name: Text
    kind: AlertKind
    wallet: Wallet | None = None
    minWallets: int | None = Field(default=None, ge=2, le=100, strict=True)
    side: Literal["BUY", "SELL"] | None = None
    instrumentId: InstrumentId | None = None
    seriesId: str | None = None
    conditionId: ConditionId | None = None
    outcome: Text | None = None
    comparison: Literal["gte", "lte"] | None = None
    threshold: FiniteFloat | None = Field(default=None, strict=True, description="Probability thresholds are fractions from 0 to 1.")
    windowMinutes: Literal[5, 15, 60] | None = None
    daysBefore: int | None = Field(default=None, strict=True, ge=0, le=30)


class AlertSwitch(Input):
    enabled: StrictBool


class AlertRule(AlertDraft):
    id: str
    enabled: bool = True
    conditionLabel: str
    createdAt: UtcDatetime
    monitorSince: UtcDatetime | None = None
    lastCheckedAt: UtcDatetime | None = None
    lastTriggeredAt: UtcDatetime | None = None
    lastStatus: AlertStatus = "pending"
    lastSource: str | None = None
    lastObservation: str | None = None
    lastQuoteAt: UtcDatetime | None = None


class AlertHit(BaseModel):
    id: str
    ruleId: str
    name: str
    kind: AlertKind
    conditionLabel: str
    triggeredAt: UtcDatetime
    source: str
    observation: str
    reportId: str | None
    evidenceId: str | None
    instrumentId: str | None
    earningsDate: date | None
    conditionId: ConditionId | None = None


class AlertCenter(BaseModel):
    rules: list[AlertRule]
    history: list[AlertHit]
    nextCursor: str | None
    automatic: bool
    quoteAlertsEnabled: bool
    macroSeries: dict[str, str]


def alerts(store: "ResearchStore", automatic: bool, cursor: int | None, *, quote_enabled: bool) -> AlertCenter:
    with store.connect() as db:
        db.execute("BEGIN")
        rules = [AlertRule.model_validate_json(data) for data, in db.execute("SELECT data FROM research_alert ORDER BY rowid DESC")]
        rows = db.execute("""
            SELECT sequence, data FROM research_alert_hit WHERE sequence < ? ORDER BY sequence DESC LIMIT 31
        """, (cursor or 2**63 - 1,)).fetchall()
    return AlertCenter(rules=rules, history=[AlertHit.model_validate_json(data) for _, data in rows[:30]],
                       nextCursor=str(rows[29][0]) if len(rows) > 30 else None, automatic=automatic,
                       quoteAlertsEnabled=quote_enabled, macroSeries=MACRO_NAMES)


def active_alerts(store: "ResearchStore") -> list[AlertRule]:
    with store.connect() as db:
        return [AlertRule.model_validate_json(data) for data, in db.execute("SELECT data FROM research_alert WHERE enabled = 1")]


def save_alert(store: "ResearchStore", draft: AlertDraft, label: str, now: datetime,
               initial: PredictionDetail | None = None) -> AlertRule:
    rule = AlertRule(**draft.model_dump(), id=uuid4().hex, conditionLabel=label, createdAt=now)
    with store.connect() as db:
        db.execute("INSERT INTO research_alert VALUES (?, 1, ?, 0, ?)", (rule.id, rule.kind, rule.model_dump_json()))
        if initial is not None and rule.kind == "probability_move":
            from .research_market_alerts import observe_move
            from .research_quote_alerts import QuoteCheck

            observe_move(db, rule, initial, now, QuoteCheck())
    return rule


class QuoteAlertsDisabled(Exception):
    pass


def switch_alert(store: "ResearchStore", rule_id: str, enabled: bool, *, allow_quotes: bool, now: datetime | None = None) -> AlertRule | None:
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data FROM research_alert WHERE id = ?", (rule_id,)).fetchone()
        if row is None:
            return None
        rule = AlertRule.model_validate_json(row[0])
        if enabled and rule.kind == "quote" and not allow_quotes:
            raise QuoteAlertsDisabled
        if rule.kind in ("large_trade", "wallet_consensus") and enabled != rule.enabled:
            db.execute("DELETE FROM consensus_active WHERE rule_id=?", (rule.id,))
            rule.monitorSince = now
            rule.lastStatus = "pending"
            rule.lastObservation = rule.lastQuoteAt = rule.lastCheckedAt = None
        if rule.kind == "probability_move" and enabled != rule.enabled:
            db.execute("DELETE FROM market_alert_sample WHERE rule_id = ?", (rule_id,))
            db.execute("UPDATE research_alert SET matched = 0 WHERE id = ?", (rule_id,))
            rule.lastStatus = "pending"
            rule.lastObservation = rule.lastQuoteAt = rule.lastCheckedAt = None
        rule.enabled = enabled
        db.execute("UPDATE research_alert SET enabled = ?, data = ? WHERE id = ?", (enabled, rule.model_dump_json(), rule_id))
        return rule


def remove_alert(store: "ResearchStore", rule_id: str) -> bool:
    with store.connect() as db:
        return db.execute("DELETE FROM research_alert WHERE id = ?", (rule_id,)).rowcount == 1


def record_alert(
    db: Connection, rule: AlertRule, now: datetime, status: AlertStatus, *, source: str | None = None,
    observation: str | None = None, mark: MarketMark | None = None, report_id: str | None = None,
    earnings_date: date | None = None, quote_at: datetime | None = None, trade: MarketTrade | None = None,
    signal_market: str | None = None, signal_id: str | None = None,
) -> bool:
    # Missing or stale data cannot re-arm a threshold that has already fired.
    if rule.createdAt > now or (rule.lastCheckedAt is not None and rule.lastCheckedAt > now):
        return False
    triggered = False
    if quote_at is not None:
        rule.lastQuoteAt = quote_at
    rule.lastCheckedAt = now
    rule.lastStatus = status
    rule.lastSource = source
    rule.lastObservation = observation
    if status == "matched" and source and observation:
        hit = AlertHit(id=uuid4().hex, ruleId=rule.id, name=rule.name, kind=rule.kind, conditionLabel=rule.conditionLabel,
                       triggeredAt=now, source=source, observation=observation, reportId=report_id,
                       evidenceId=mark.evidenceId if mark else None, instrumentId=rule.instrumentId, earningsDate=earnings_date,
                       conditionId=trade.conditionId if trade else signal_market or rule.conditionId)
        # Thresholds fire on entry. An upcoming release fires once per confirmed local date across providers.
        observed = quote_at or earnings_date
        observation_id = signal_id or (trade.id if trade else observed.isoformat() if observed else report_id)
        inserted = db.execute("""
            INSERT OR IGNORE INTO research_alert_hit(rule_id, observation_id, data)
            SELECT id, ?, ? FROM research_alert WHERE id = ? AND (matched = 0 OR kind IN ('earnings','large_trade','wallet_consensus'))
        """, (observation_id, hit.model_dump_json(), rule.id))
        if inserted.rowcount:
            triggered = True
            rule.lastTriggeredAt = now
            if rule.kind in ("probability_move", "large_trade", "wallet_consensus"):
                # Snapshot recipients with the hit. Later subscribers never receive past alerts.
                db.execute("""
                    INSERT INTO market_push_queue(device, hit, payload, created, due)
                    SELECT id, ?, ?, ?, ? FROM market_push_subscription
                """, (hit.id, hit.model_dump_json(), now.timestamp(), now.timestamp()))
    matched = status == "matched" if status in ("waiting", "matched") else None
    db.execute("UPDATE research_alert SET data = ?, matched = coalesce(?, matched) WHERE id = ?",
               (rule.model_dump_json(), matched, rule.id))
    return triggered


def evaluate_alerts(
    db: Connection, report: ResearchReport, snapshots: dict[str, Overview], *, checked_at: datetime | None = None,
) -> None:
    rows = db.execute("SELECT data FROM research_alert WHERE enabled = 1 AND kind NOT IN ('earnings', 'quote', 'probability_move', 'large_trade', 'wallet_consensus')").fetchall()
    if not rows:
        return
    marks = {item.id: item for item in report.marks}
    evidence = {item.id: item for item in report.evidence}
    now = checked_at or report.createdAt
    for data, in rows:
        rule = AlertRule.model_validate_json(data)
        key = rule.instrumentId or rule.seriesId or f"{rule.conditionId}:{rule.outcome}"
        mark = marks.get(key)
        if mark is None or mark.status != "fresh":
            record_alert(db, rule, now, "stale" if mark and mark.status == "stale" else "unavailable",
                    source=mark.source if mark else None)
            continue
        item = evidence.get(mark.evidenceId)
        if (item is None or (item.observedAt and item.observedAt > now) or (mark.date and mark.date > now.date())
                or (mark.asOf and mark.asOf > now)):
            record_alert(db, rule, now, "unavailable", source=mark.source)
            continue
        value = mark.value
        unit = mark.unit
        if rule.kind == "probability":
            market = item.polymarket
            if (mark.quality != "midpoint" or mark.asOf is None or not market or market.conditionId != rule.conditionId
                    or (market.marketEndUtc and market.marketEndUtc <= now)):
                record_alert(db, rule, now, "unavailable", source=mark.source)
                continue
            if now - mark.asOf > QUOTE_MAX_AGE:
                record_alert(db, rule, now, "stale", source=mark.source)
                continue
            value /= 100
        elif rule.kind == "volume":
            snapshot = snapshots.get(key)
            last = snapshot.indicators[-1] if snapshot and snapshot.indicators else None
            if not last or last.sessionDate != mark.date or last.relativeVolume20 is None:
                record_alert(db, rule, now, "unavailable", source=mark.source)
                continue
            value, unit = last.relativeVolume20, "倍"
        met = value >= rule.threshold if rule.comparison == "gte" else value <= rule.threshold
        stamp = mark.date.isoformat() if mark.date else f"{mark.asOf:%Y-%m-%d %H:%M UTC}" if mark.asOf else ""
        amount = mark.value if rule.kind == "probability" else value
        record_alert(db, rule, now, "matched" if met else "waiting", source=mark.source,
                observation=f"{stamp} · {amount:,.10g} {unit}", mark=mark, report_id=report.id)


def evaluate_earnings_alerts(store: "ResearchStore", calendar: EarningsCalendar, now: datetime) -> None:
    today = now.astimezone(NEW_YORK).date()
    checks = {check.source: check for check in calendar.sources}
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT data FROM research_alert WHERE enabled = 1 AND kind = 'earnings'").fetchall()
        for data, in rows:
            rule = AlertRule.model_validate_json(data)
            dates = [row for row in calendar.rows if row.instrumentId == rule.instrumentId and row.confirmed
                     and row.date >= today and row.actualAvailableAt is None and row.actualRevenue is None
                     and (row.vendorUpdatedAt is None or row.vendorUpdatedAt <= now)]
            if not dates:
                record_alert(db, rule, now, "unavailable")
                continue
            current = [row for row in dates if row.source == "demo" or (
                (check := checks.get(row.source)) and check.status == "ok" and check.checkedAt
                and now - timedelta(days=1) <= check.checkedAt <= now
            )]
            if not current:
                record_alert(db, rule, now, "stale", source=dates[0].source)
                continue
            row = min(current, key=lambda item: item.date)
            days = (row.date - today).days
            record_alert(db, rule, now, "matched" if days <= rule.daysBefore else "waiting", source=row.source,
                    observation=f"美东 {row.date} · {'今天' if days == 0 else f'还有 {days} 天'}", earnings_date=row.date)


@dataclass(frozen=True)
class AlertQuote:
    meta: SourceMeta
    elapsed_ms: float
    target: str | None
    quote: tuple[MarketMark, EvidenceItem] | None = None
    reason: str | None = None


async def alert_quotes(
    rules: list[AlertRule], markets: PredictionMarkets, clock: Callable[[], datetime], existing: MarketMark | None,
) -> list[AlertQuote]:
    targets = dict.fromkeys((rule.conditionId, rule.outcome) for rule in rules if rule.kind == "probability"
                            and (not existing or existing.id != f"{rule.conditionId}:{rule.outcome}"))
    limit = asyncio.Semaphore(4)

    async def observe(condition: str, outcome: str) -> AlertQuote:
        detail = None
        reason = None
        async with limit:
            started = perf_counter()
            try:
                async with asyncio.timeout(8):
                    detail = await markets.probability_detail(condition, outcome)
            except (TimeoutError, UpstreamUnavailable) as exc:
                reason = "timeout" if isinstance(exc, TimeoutError) else "upstream_unavailable"
            elapsed = (perf_counter() - started) * 1000
        now = clock()
        quote = None
        if detail and detail.tradingStatus == "open" and detail.resolutionStatus != "settled" and (
            detail.marketEndUtc is None or detail.marketEndUtc > now
        ):
            quote = probability_mark(detail, outcome, now)
            if not quote and any(item.reason == "upstream_unavailable" and item.label.casefold() == outcome.casefold()
                                 for item in detail.outcomes):
                reason = "upstream_unavailable"
        if quote:
            mark, _ = quote
            meta = SourceMeta(source=mark.source, fetchedAt=mark.asOf, through=mark.asOf,
                              status=mark.status, venue="Polymarket")
        else:
            meta = SourceMeta(source=detail.source if detail else markets.source.name, through=None,
                              fetchedAt=None if reason else now, status="unavailable" if reason else "empty",
                              venue="Polymarket")
        target = outcome if outcome in ("Yes", "No") else None
        return AlertQuote(meta, elapsed, target, quote, reason)

    return await asyncio.gather(*(observe(*target) for target in targets))
