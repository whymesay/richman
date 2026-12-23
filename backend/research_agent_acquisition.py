"""Host-side gap detection, public feed routing and durable source comparisons."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import logging
import os
from threading import Lock
from time import monotonic
from uuid import uuid4

import httpx

from .crypto import CRYPTO_VENDORS, VENDORS_BY_QUOTE
from .market import MarketData, _assemble_overview, current_price_session, overview_for
from .market_vendors import EQUITY_VENDORS
from .models import SourceMeta
from .research_agent_archive import MAX_AGE
from .research_agent_discovery import Discovery, apply_search, selected_source
from .research_agent_web_data import SERIES, audit_raw
from .research_agent_feeds import MACRO_FEEDS, FeedCooldown, PublicFeeds
from .research_agent_source_check import SourcePacket, differences, tolerance
from .research_investigation import usable, valid_mark
from .research_metrics import prediction_close_at, trailing_completed_closes
from .research_models import AgentSourceCheck
from .research_store import _iso
from .vendor_config import demo_data_enabled, vendor_order

LOGGER = logging.getLogger(__name__)


def checks_for(db, report_id):
    if not report_id or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_agent_source'"
    ).fetchone():
        return []
    results = []
    for version, topic, raw in db.execute("""
        SELECT version,topic,data FROM research_agent_source WHERE rowid IN (
            SELECT max(rowid) FROM research_agent_source WHERE report_id=? GROUP BY topic
        ) ORDER BY topic
    """, (report_id,)):
        try:
            packet = SourcePacket.model_validate_json(raw)
            if packet.version() == version and packet.check.reportId == report_id and packet.check.topic == topic:
                results.append(packet.check)
        except ValueError:
            LOGGER.warning("Invalid archived source comparison")
    return results


def _error(exc):
    if isinstance(exc, FeedCooldown):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code in (401, 403):
            return "denied"
        if exc.response.status_code == 429:
            return "rate_limit"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    if isinstance(exc, (KeyError, OSError, httpx.HTTPError)):
        return "missing"
    return "invalid"


class Acquisition:
    def __init__(self, engine, feeds=None, discovery=None):
        self.engine = engine
        self.store = engine.store
        self.feeds = feeds or PublicFeeds(engine)
        self.discovery = discovery if feeds is not None else discovery or Discovery(engine)
        self._locks = [Lock() for _ in range(32)]

    def enabled(self):
        if (not self.engine.automatic or demo_data_enabled() or self.store.read_only
                or os.getenv("RICHMAN_AGENT_EXTERNAL", "1") != "1"):
            return False
        with self.store.connect() as db:
            return not db.execute("SELECT 1 FROM research_agent_control WHERE id=1 AND paused=1").fetchone()

    def searchable(self, topic):
        if not self.discovery or os.getenv("RICHMAN_AGENT_WEB_SEARCH", "1") != "1" or not self.enabled():
            return False
        if topic in SERIES:
            group, variable = "macro", "RICHMAN_MACRO_VENDORS"
        elif topic in self.engine.instruments and topic in self.engine._watched_assets():
            inst = self.engine.instruments[topic]
            group, variable = ("cryptoUsd" if inst.currency == "USD" else "cryptoUsdt",
                               "RICHMAN_CRYPTO_VENDORS") if inst.assetClass == "crypto" else ("equity", "RICHMAN_EQUITY_VENDORS")
        else:
            return False
        prefs = self.engine.feed_preferences
        restricted = os.getenv(variable) or prefs and group in prefs.orders
        return not restricted or os.getenv("RICHMAN_AGENT_WEB_SEARCH") == "1"

    def routes(self, topic, primary):
        prefs = self.engine.feed_preferences
        orders = prefs.orders if prefs else {}
        if topic in MACRO_FEEDS:
            if ("macro" in orders or os.getenv("RICHMAN_MACRO_VENDORS")) and not os.getenv("RICHMAN_AGENT_EXTERNAL"):
                return []
            names = [MACRO_FEEDS[topic]]
        else:
            instrument = self.engine.instruments.get(topic)
            if not instrument:
                return []
            crypto = instrument.assetClass == "crypto"
            feed = "cryptoUsd" if crypto and instrument.currency == "USD" else "cryptoUsdt" if crypto else "equity"
            variable = "RICHMAN_CRYPTO_VENDORS" if crypto else "RICHMAN_EQUITY_VENDORS"
            allowed = VENDORS_BY_QUOTE[instrument.currency] if crypto else EQUITY_VENDORS
            defaults = vendor_order(variable, CRYPTO_VENDORS if crypto else EQUITY_VENDORS)
            names = [name for name in orders.get(feed, defaults) if name in allowed]
            # A deployment's explicit source selection stays authoritative.
            if instrument.currency == "USD" and (os.getenv("RICHMAN_AGENT_EXTERNAL") == "1" or
                                                  feed not in orders and not os.getenv(variable)):
                names.insert(0, "kraken" if crypto else "nasdaq")
        return [name for name in dict.fromkeys(names) if name != primary]

    def _snapshot(self, topic, source, day):
        inst = self.engine.instruments[topic]
        if source in ("nasdaq", "kraken"):
            bars = self.feeds.prices(topic, source, day)
            meta = SourceMeta(source=source, status="fresh", fetchedAt=self.engine.now(),
                              through=prediction_close_at(inst.assetClass, day))
            snapshot = overview_for(inst, MarketData(bars, [], meta, SourceMeta(
                source="none", status="empty", fetchedAt=None, through=None)))
        else:
            snapshot = self.engine.overview_from(topic, source) if self.engine.overview_from else None
        now = self.engine.now()
        if (not snapshot or snapshot.instrument != inst or snapshot.marketMeta.source != source
                or snapshot.marketMeta.status != "fresh" or not snapshot.marketMeta.fetchedAt
                or snapshot.marketMeta.fetchedAt > now or not snapshot.bars
                or snapshot.bars[-1].sessionDate != day or not snapshot.marketMeta.through
                or snapshot.marketMeta.through != prediction_close_at(inst.assetClass, day)
                or snapshot.marketMeta.through > now):
            raise KeyError("missing_matching_session")
        return snapshot

    def repair(self, watched, snapshots):
        """Before sealing a report, replace a broken series as a whole. Never mix bars."""
        if not self.enabled():
            return []
        # Never start an unbounded series of retries on the report's critical path.
        deadline = monotonic() + 15
        repaired = []
        for topic in watched:
            inst = self.engine.instruments.get(topic)
            if not inst:
                continue
            now = self.engine.now()
            day = current_price_session(inst.assetClass, now, completed_equity=True)
            prior = snapshots.get(topic)
            if prior and prior.bars and prior.bars[-1].sessionDate > day:
                # Keep the active session intact. Only the closed-day comparison may use older bars.
                continue
            current = (prior and prior.bars and prior.marketMeta.status == "fresh"
                       and prior.bars[-1].sessionDate == day)
            if current and len(trailing_completed_closes(prior, now, 61)) == 61:
                continue
            for source in self.routes(topic, prior.marketMeta.source if current else None):
                if monotonic() >= deadline or not self.enabled():
                    return repaired
                try:
                    other = self._snapshot(topic, source, day)
                    if len(trailing_completed_closes(other, self.engine.now(), 61)) < 61:
                        continue
                    if prior and prior.marketMeta.status in ("fresh", "stale"):
                        existing = {b.sessionDate: b.close for b in prior.bars if b.sessionDate <= day}
                        if differences(topic, [(b.sessionDate, b.close) for b in other.bars], existing):
                            continue
                    if prior and prior.news:
                        other = _assemble_overview(inst, other.bars, other.indicators, prior.news,
                                                   other.marketMeta, prior.newsMeta)
                    snapshots[topic] = other
                    repaired.append(f"{inst.symbol}（{source}，整段补采至 {day}）")
                    break
                except Exception as exc:
                    LOGGER.debug("Daily source unavailable (%s)", _error(exc))
        return repaired

    def _collect(self, report, topic, anchor):
        day = anchor.eventDate
        history = False
        reference = {}
        if anchor.kind == "price":
            snapshot = self.store.report_snapshot(report.id, topic)
            history = not snapshot or len(trailing_completed_closes(snapshot, report.createdAt, 61)) < 61
            if snapshot and snapshot.marketMeta.source == anchor.source and snapshot.instrument.id == topic:
                reference = {b.sessionDate: b.close for b in snapshot.bars if b.sessionDate <= day}
        attempted = []
        reason = "unsupported"
        closes = []
        alternate = value = None
        state = "unsupported"
        for name in self.routes(topic, anchor.source):
            if not self.enabled():
                return None
            attempted.append(name)
            try:
                if anchor.kind == "macro":
                    if anchor.unit != {"CPIAUCSL": "指数点", "DTWEXBGS": "指数点", "T10Y2Y": "个百分点"}.get(topic, "%"):
                        raise ValueError("unit_mismatch")
                    value = self.feeds.macro(topic, day)
                else:
                    snap = self._snapshot(topic, name, day)
                    if (snap.instrument.quote or snap.instrument.currency) != anchor.unit:
                        raise ValueError("unit_mismatch")
                    bars = trailing_completed_closes(snap, report.createdAt, 61)
                    if not bars or bars[-1].sessionDate != day:
                        raise KeyError("missing_session")
                    closes = [(bar.sessionDate, bar.close) for bar in bars]
                    value = closes[-1][1]
                alternate, reason = name, None
                state = "matched" if abs(value - anchor.value) <= tolerance(topic, anchor.value) else "conflict"
                break
            except Exception as exc:
                state = "unavailable"
                error = _error(exc)
                if reason in ("unsupported", "missing"):
                    reason = error
        reference = {d: reference[d] for d, _ in closes if d in reference}
        check = AgentSourceCheck(reportId=report.id, topic=topic, sessionDate=day, checkedAt=self.engine.now(),
                                 primary=anchor.source, primaryValue=anchor.value, unit=anchor.unit,
                                 alternate=alternate, alternateValue=value, state=state, attempted=attempted,
                                 tolerance=tolerance(topic, anchor.value), gap="history" if history else "single_source",
                                 sessions=len(closes), reason=reason, comparedSessions=len(reference),
                                 divergentDates=differences(topic, closes, reference))
        return SourcePacket(check=check, closes=closes, reference=reference)

    def for_origin(self, origin):
        report = self.store.report(origin.reportId)
        if not report or report.id != origin.reportId:
            raise ValueError("missing_trigger")
        if not any(m.id == origin.topic and m.evidenceId in origin.evidenceIds for m in report.marks):
            return None
        return self.capture(report, origin.topic)

    def capture(self, report, topic):
        if not self.enabled():
            return None
        now = self.engine.now()
        if not now - MAX_AGE <= report.createdAt <= now:
            return None
        marks = [m for m in report.marks if m.id == topic and m.category in ("equity", "crypto", "macro")]
        if len(marks) != 1:
            return None
        mark = marks[0]
        if mark.category != "macro" and topic not in self.engine._watched_assets():
            return None
        items = [row for row in report.evidence if row.id == mark.evidenceId]
        if len(items) != 1:
            return None
        anchor = items[0]
        if (not anchor.eventDate or not anchor.unit or anchor.source == "demo" or anchor.value is None
                or not usable(anchor, report.createdAt) or not valid_mark(mark, anchor, report.createdAt)):
            return None
        with self._locks[hash(topic) % len(self._locks)]:
            return self._capture(report, topic, anchor)

    def _capture(self, report, topic, anchor):
        owner = uuid4().hex
        now = self.engine.now()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            claimed = db.execute("""
                INSERT INTO research_agent_source_job(report_id,topic,owner,retry_at) VALUES(?,?,?,?)
                ON CONFLICT(report_id,topic) DO UPDATE SET owner=excluded.owner,retry_at=excluded.retry_at
                WHERE retry_at<=?
            """, (report.id, topic, owner, _iso(now + timedelta(minutes=3)), _iso(now))).rowcount
            row = db.execute("""
                SELECT version,data FROM research_agent_source WHERE report_id=? AND topic=?
                ORDER BY rowid DESC LIMIT 1
            """, (report.id, topic)).fetchone()
            if not claimed and not row:
                raise ValueError("source_check_in_progress")
        previous = None
        if row:
            previous = SourcePacket.model_validate_json(row[1])
            if (previous.version() != row[0] or not previous.validate_for(anchor, topic, report.id)
                    or not report.createdAt <= previous.check.checkedAt <= now):
                raise ValueError("invalid_source_packet")
            if previous.check.search:
                with self.store.connect() as db:
                    audit_raw(db, previous.check.search, previous.check)
        upgrade = not claimed
        if upgrade:
            if (previous.check.state not in ("unavailable", "unsupported") or previous.check.search
                    or not self.searchable(topic)):
                return previous
            # Search other publishers without retrying a refused provider before its existing deadline.
            packet = previous.model_copy(deep=True)
        else:
            packet = self._collect(report, topic, anchor)
        if not packet or not self.enabled():
            return None
        check = packet.check
        pending_web = (previous and previous.check.state == "conflict"
                       and previous.check.alternate.startswith("web:"))
        if (check.state != "matched" or pending_web) and self.searchable(topic):
            search = self.discovery.find(check, "datasets", lambda: self.searchable(topic))
            if not search:
                return None
            if check.state == "matched":
                if not any(item.result == "conflict" for item in search.candidates):
                    apply_search(check, search)
            else:
                apply_search(check, search)
        if not packet.validate_for(anchor, topic, report.id):
            raise ValueError("invalid_source_result")
        delay = 60 if check.reason == "denied" else 15
        retry = (report.createdAt + MAX_AGE + timedelta(minutes=1) if check.state == "matched"
                 or check.state == "unsupported" and not check.search
                 else check.checkedAt + timedelta(minutes=delay))
        unresolved = (previous and previous.check.state == "conflict" and (
            check.state in ("unavailable", "unsupported")
            or check.state == "matched" and previous.check.alternate != check.alternate and not (
                pending_web and check.search and any(
                    item.result == "matched" and selected_source(item) == previous.check.alternate
                    for item in check.search.candidates
                )
            )
        ))
        if unresolved:
            retry = check.checkedAt + timedelta(minutes=delay)
        with self.store.connect() as db:
            if upgrade:
                changed = db.execute("""
                    UPDATE research_agent_source_job SET retry_at=?,owner=? WHERE report_id=? AND topic=?
                    AND retry_at>? AND ?=(SELECT version FROM research_agent_source
                        WHERE report_id=? AND topic=? ORDER BY rowid DESC LIMIT 1)
                """, (_iso(retry), owner, report.id, topic, _iso(check.checkedAt), previous.version(),
                      report.id, topic)).rowcount
            else:
                changed = db.execute("""
                    UPDATE research_agent_source_job SET retry_at=? WHERE report_id=? AND topic=? AND owner=? AND retry_at>?
                """, (_iso(retry), report.id, topic, owner, _iso(check.checkedAt))).rowcount
            if not changed:
                raise ValueError("source_lease_expired")
            if unresolved:
                # A failed follow-up cannot resolve a known contradiction or certify a single source.
                return previous
            db.execute("INSERT OR IGNORE INTO research_agent_source VALUES(?,?,?,?,?)",
                       (packet.version(), report.id, topic, _iso(check.checkedAt), packet.model_dump_json()))
        return packet

    def scan(self):
        if not self.enabled():
            return
        now = self.engine.now()
        with self.store.connect() as db:
            row = db.execute("""
                SELECT id FROM research_report WHERE created BETWEEN ? AND ? ORDER BY rowid DESC LIMIT 1
            """, (_iso(now - MAX_AGE), _iso(now))).fetchone()
            if not row:
                return
            blocked = db.execute("""
                SELECT o.report_id,o.topic FROM research_agent_origin o
                JOIN research_agent_task t ON t.id=o.task_id
                JOIN research_report r ON r.id=o.report_id
                JOIN research_agent_source_job j ON j.report_id=o.report_id AND j.topic=o.topic
                WHERE t.status='needs_review' AND t.isolated=0 AND r.id<>? AND r.created BETWEEN ? AND ?
                  AND j.retry_at<=? AND o.rowid=(SELECT max(rowid) FROM research_agent_origin WHERE topic=o.topic)
                  AND CASE WHEN json_valid(t.data) THEN json_extract(t.data,'$.waitingForEvidence')=1
                      AND json_extract(t.data,'$.steps[0].output.packet.check.state')='conflict' END
            """, (row[0], _iso(now - MAX_AGE), _iso(now), _iso(now))).fetchall()
            done = {r[0] for r in db.execute("""
                SELECT topic FROM research_agent_source_job WHERE report_id=? AND retry_at>?
            """, (row[0], _iso(now)))}
            upgrades = db.execute("""
                SELECT topic FROM research_agent_source WHERE rowid IN (
                    SELECT max(rowid) FROM research_agent_source WHERE report_id=? GROUP BY topic
                ) AND CASE WHEN json_valid(data) THEN json_extract(data,'$.check.search') IS NULL
                    AND json_extract(data,'$.check.state') IN ('unavailable','unsupported') END
            """, (row[0],)).fetchall()
        for topic, in upgrades:
            if self.searchable(topic):
                done.discard(topic)
        report = self.store.report(row[0])
        if not report or report.id != row[0]:
            return
        topics = [m.id for m in report.marks if m.id not in done and m.status == "fresh"
                  and m.category in ("equity", "crypto", "macro") and not m.id.endswith(":intraday")]
        work = [(report, topic) for topic in topics]
        for report_id, topic in blocked:
            prior = self.store.report(report_id)
            if prior and prior.id == report_id:
                work.append((prior, topic))
        if work:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(lambda pair: self.capture(*pair), work))
