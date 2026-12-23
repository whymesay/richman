"""Turn published evidence into idempotent, version-pinned research assignments."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
import json
import logging
import os
from uuid import uuid4

from .research_agent_archive import evidence_version, read_agent_result
from .research_agent_events import outstanding_event
from .research_agent_retests import outstanding_metric
from .research_agent_followups import verified_follow_ups
from .research_agent_news import archived_reference, direct_story, new_articles
from .research_analysis import key, news_available_at
from .research_investigation import (
    MAX_AGE, outcome_window, recover_comparison, trigger_version, usable, valid_mark,
)
from .research_model import service_id
from .research_models import (
    AgentAutomationPolicy, AgentAutomationStatus, AgentOrigin, AgentTaskRequest, AgentTaskResult,
    AgentQualityIssue, AgentRunQuality, AgentTopic, AgentTopicFilter, AgentTopicPage, EvidenceItem, ResearchReport,
)
from .research_store import ResearchConflict, _iso, expire_stale_queue, has_stale_queue

SCAN_SECONDS = 30
BACKFILL_PRIORITY = 20
BACKFILL_BATCH = timedelta(minutes=2)
NEWS_BATCH = timedelta(minutes=10)
AGE_STEP = timedelta(minutes=5)
REPORT_BATCH = 16
TRIGGERS_PER_TOPIC = 12
LOGGER = logging.getLogger(__name__)
SIGNALS = {
    "price": "价格异动", "volume": "成交量异动", "relative": "相对强弱变化", "divergence": "跨市场分化",
    "probability": "合约概率异动", "derivative": "衍生品信号", "event": "事件更新",
    "thesis": "主题证据更新", "arbitrage": "合约报价异常",
}
DIRECTIONS = {
    "price": "价格与成交量", "macro": "宏观数据", "news": "公告或新闻正文", "fundamental": "财务披露",
    "probability": "合约概率与规则", "derivative": "衍生品数据",
}


def provider_for(engine):
    if getattr(engine, "local_model", None) is not None:
        return "local_model"
    if getattr(engine, "acp_agent_model", None) is not None:
        return "acp"
    return None


def _news_enabled(engine) -> bool:
    archive = getattr(engine, "news_archive", None)
    return archive is not None and archive.enabled


def policy(db, engine) -> AgentAutomationPolicy:
    row = db.execute("SELECT revision,paused,allow_acp,acp_route FROM research_agent_control WHERE id=1").fetchone()
    revision, paused, acp, saved = row or (0, 0, 0, None)
    route = service_id(getattr(engine, "acp_agent_model", None))
    return AgentAutomationPolicy(revision=revision, paused=bool(paused), acpRoute=route,
                                 allowAcp=bool(acp and route and saved == route))


def configure(engine, edit: AgentAutomationPolicy) -> None:
    store = engine.store
    if store.read_only:
        raise ResearchConflict("agent_read_only")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        current = policy(db, engine)
        if current.revision != edit.revision or edit.allowAcp and (not current.acpRoute or current.acpRoute != edit.acpRoute):
            raise ResearchConflict("agent_automation_changed")
        db.execute("""
            INSERT INTO research_agent_control(id,revision,paused,allow_acp,acp_route) VALUES(1,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, paused=excluded.paused,
                allow_acp=excluded.allow_acp, acp_route=excluded.acp_route
        """, (edit.revision + 1, edit.paused, edit.allowAcp, current.acpRoute if edit.allowAcp else None))


def _has_history(store) -> bool:
    # A read-only restore cannot run additive migrations. Older archives
    # contain only manual jobs, which remain available through the queue.
    if not store.read_only:
        return True
    with store.connect() as db:
        return db.execute("""
            SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN
              ('research_agent_origin','research_agent_control','research_agent_pending')
        """).fetchone()[0] == 3


def _quality_issue(task: AgentTaskResult | None) -> str:
    if task is None:
        return "archive"
    if task.waitingForEvidence:
        return "waiting"
    last = task.modelCalls[-1].outcome if task.modelCalls else None
    if task.failure or last in ("timeout", "error"):
        return "service"
    if last == "invalid":
        return "invalid_reply"
    if last == "insufficient":
        return "insufficient"
    return "review"


def run_quality(store) -> AgentRunQuality | None:
    """Summarize finalized automatic assignments, never a truncated queue page.

    Keep every declined assignment in the denominator. Corrupt records are
    counted but contribute neither claims, usage nor links to their contents.
    """
    if not _has_history(store):
        return None
    with store.connect() as db:
        db.execute("BEGIN")
        # Walk the small origin index backwards and stop after 24 matches.
        # SQLite can otherwise choose the task status index and sort the
        # entire archive, including its large evidence JSON, on every poll.
        rows = db.execute("""
            SELECT o.rowid, o.task_id, o.topic, o.report_id, t.status, CASE WHEN t.isolated=0 THEN t.data END
            FROM research_agent_origin o CROSS JOIN research_agent_task t ON t.id=o.task_id
            WHERE t.status IN ('completed','failed','needs_review')
            ORDER BY o.rowid DESC LIMIT 24
        """).fetchall()
        if not rows:
            return None
        sample = {
            task_id: (seq, read_agent_result(raw, task_id, state, topic=topic, report_id=report_id))
            for seq, task_id, topic, report_id, state, raw in rows
        }
        follow_ups, unverified = verified_follow_ups(db, sample)
    published = revised = checked = retries = 0
    issues = {}
    calls = []
    for _, task in sample.values():
        if task:
            calls.extend(task.modelCalls)
            retries += task.automaticRetries
        if task and task.status == "completed":
            published += 1
            revised += any(review.outcome == "revise" for review in task.reviews)
            checked += bool(task.reviews[-1].directionChecks)
        else:
            reason = _quality_issue(task)
            if reason not in issues:
                issues[reason] = AgentQualityIssue(reason=reason, count=1, latestTaskId=task.id if task else None)
            else:
                issues[reason].count += 1
    durations = sorted(call.durationMs for call in calls)
    usage = [call for call in calls if call.inputTokens is not None and call.outputTokens is not None]

    def percentile(p):
        # Nearest rank. With a single sample both figures show that sample.
        return durations[(len(durations) * p + 99) // 100 - 1] if durations else None

    return AgentRunQuality(
        sampled=len(rows), published=published, revised=revised, checkedDirections=checked,
        automaticRetries=retries, issues=list(issues.values()), calls=len(calls),
        followUps=follow_ups, unverifiedFollowUps=unverified,
        challengeCalls=sum(call.phase == "challenge" for call in calls),
        invalidReplies=sum(call.outcome == "invalid" for call in calls),
        p50Ms=percentile(50), p95Ms=percentile(95), usageSamples=len(usage),
        inputTokens=sum(call.inputTokens for call in usage) if usage else None,
        outputTokens=sum(call.outputTokens for call in usage) if usage else None,
    )


# Missing data is a recoverable wait, distinct from a publication or service failure.
_AWAITING = """CASE WHEN t.status='needs_review' AND json_valid(t.data)
               THEN coalesce(json_extract(t.data,'$.waitingForEvidence'),0)=1 ELSE 0 END"""


def active_backoff(db, model, now: datetime):
    """The earliest permitted joint request depends on both writer and reviewer."""
    return db.execute("""
        SELECT until,reason,service FROM research_agent_backoff WHERE service IN (?, ?) AND until>?
        ORDER BY until DESC, service LIMIT 1
    """, (service_id(model), service_id(model, reviewer=True), _iso(now))).fetchone()


def status(engine, now: datetime, *, degraded: bool = False, next_scan=None) -> AgentAutomationStatus:
    store = engine.store
    provider = provider_for(engine)
    model = getattr(engine, "local_model", None) or getattr(engine, "acp_agent_model", None)
    options = AgentAutomationPolicy(revision=0, paused=True, allowAcp=False)
    active = pending = tracked = completed = attention = awaiting = 0
    source_checks = []
    last = blocked = None
    if _has_history(store):
        with store.connect() as db:
            db.execute("BEGIN")
            if not store.read_only:
                options = policy(db, engine)
                blocked = active_backoff(db, model, now)
            last = db.execute("""
                SELECT c.last_report,c.scanned,c.topics,r.created FROM research_agent_control c
                LEFT JOIN research_report r ON r.id=c.last_report WHERE c.id=1
            """).fetchone()
            if getattr(engine, "acquisition", None) or store.read_only or last:
                from .research_agent_acquisition import checks_for
                current = db.execute("""
                    SELECT id FROM research_report WHERE created<=? ORDER BY rowid DESC LIMIT 1
                """, (_iso(now),)).fetchone()
                if current:
                    source_checks = checks_for(db, current[0])
            pending = db.execute("SELECT count(*) FROM research_agent_pending").fetchone()[0]
            active, tracked, completed = db.execute("""
                SELECT count(*) FILTER(WHERE t.status IN ('queued','running')),
                       count(DISTINCT o.topic) FILTER(WHERE t.status='completed'),
                       count(*) FILTER(WHERE t.status='completed')
                FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
            """).fetchone()
            unresolved, awaiting = db.execute(f"""
                SELECT count(*), count(*) FILTER(WHERE {_AWAITING})
                FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
                WHERE t.status IN ('needs_review','failed') AND t.isolated=0 AND o.rowid IN (
                    SELECT max(rowid) FROM research_agent_origin GROUP BY topic
                )
            """).fetchone()
            attention = unresolved - awaiting
    if store.read_only:
        state = "read_only"
    elif options.paused:
        state = "paused"
    elif not engine.automatic:
        state = "scheduler_off"
    elif not model:
        state = "model_required"
    elif provider == "acp" and not options.allowAcp:
        state = "acp_approval"
    elif blocked:
        state = "cooldown"
    elif degraded:
        state = "degraded"
    elif not last or not last[3] or not _iso(now - MAX_AGE) <= last[3] <= _iso(now):
        state = "waiting_report"
    else:
        state = "watching" if last[2] else "no_evidence"
    return AgentAutomationStatus(
        sourceChecks=source_checks,
        blockedUntil=datetime.fromisoformat(blocked[0]) if blocked else None,
        blockedReason=blocked[1] if blocked else None,
        blockedPhase=("challenge" if blocked[2] == service_id(model, reviewer=True) else "analysis") if blocked else None,
        policy=options, state=state, model=getattr(model, "name", None), provider=provider,
        reviewModel=getattr(model, "review_name", None),
        lastReportId=last[0] if last else None,
        lastScanAt=datetime.fromisoformat(last[1]) if last and last[1] else None,
        nextScanAt=max(now, next_scan) if next_scan and state in {
            "watching", "waiting_report", "no_evidence", "degraded",
        } else None,
        active=active, pending=pending, tracked=tracked, completed=completed, needsAttention=attention,
        awaitingEvidence=awaiting,
        tokenLimit=getattr(model, "max_tokens", None),
        newsEnabled=_news_enabled(engine),
        adminRequired=bool(os.getenv("RICHMAN_AGENT_ADMIN_TOKEN", "").strip()),
    )


def topic_page(store, view: AgentTopicFilter, page: int, history: str | None = None,
               report_id: str | None = None) -> AgentTopicPage:
    """Read the newest state per topic, one subject's history or one report's assignments."""
    size = 8
    items = []
    total = unverified = 0
    outcomes = None
    if _has_history(store):
        predicate = {
            "all": "1",
            "attention": f"t.status IN ('failed','needs_review') AND NOT ({_AWAITING})",
            "waiting": _AWAITING,
            "events": "t.status='completed' AND json_array_length(t.data, '$.eventWindows') > 0",
            "retests": "t.status='completed' AND json_array_length(t.data, '$.metricChecks') > 0",
            "follow_up": "json_extract(t.data, '$.origin.previousTaskId') IS NOT NULL",
            "challenged": "t.status='completed' AND json_extract(t.data, '$.tracking.verdict')='challenged'",
            "missed": "t.status='completed' AND json_extract(t.data, '$.comparison.result')='missed'",
        }[view]
        # The default directory and history can page by the origin index.
        # Parse large evidence only on the visible page or for a JSON filter.
        if view not in ("all", "attention", "waiting"):
            predicate = f"CASE WHEN json_valid(t.data) THEN ({predicate}) END"
        selection = "SELECT max(rowid) AS newest, count(*) AS updates FROM research_agent_origin GROUP BY topic"
        params = ()
        priority = "0"
        if report_id is not None:
            # Preserve each task's historical ordinal even when a newer report
            # or a later article has already triggered another investigation.
            selection = """SELECT r.rowid AS newest,
                                  (SELECT count(*) FROM research_agent_origin h
                                   WHERE h.topic=r.topic AND h.rowid<=r.rowid) AS updates
                           FROM research_agent_origin r WHERE r.report_id=?"""
            params = (report_id,)
            priority = """CASE
                WHEN NOT json_valid(t.data) THEN 5
                WHEN t.status='completed' AND json_extract(t.data,'$.comparison.result')='missed' THEN 0
                WHEN t.status='completed' AND json_extract(t.data,'$.tracking.verdict')='challenged' THEN 1
                WHEN t.status IN ('failed','needs_review') THEN 2
                WHEN t.status='completed' THEN 3 ELSE 4 END"""
        elif history is not None:
            selection = """SELECT rowid AS newest, row_number() OVER (ORDER BY rowid) AS updates
                           FROM research_agent_origin WHERE topic=?"""
            params = (history,)
        base = f"""
            FROM ({selection}) x
            JOIN research_agent_origin o ON o.rowid=x.newest
            JOIN research_agent_task t ON t.id=o.task_id
            WHERE t.isolated=0 AND ({predicate})
        """
        with store.connect() as db:
            db.execute("BEGIN")
            if history:
                outcomes = outcome_window(db, history)
            # Evaluate JSON predicates once, retaining only IDs and order for
            # paging. Join large task bodies after clamping to the last page.
            rows = db.execute(f"""
                WITH matches AS MATERIALIZED (
                    SELECT o.topic, t.id, x.updates, o.report_id, o.rowid AS seq, {priority} AS rank
                    {base}
                ), totals AS (SELECT count(*) AS n FROM matches),
                visible AS (
                    SELECT * FROM matches ORDER BY rank, seq DESC LIMIT ?
                    OFFSET (SELECT min(?, (n-1)/?) * ? FROM totals)
                )
                SELECT v.topic, t.id, t.status, v.updates, v.report_id,
                       CASE WHEN json_valid(t.data) THEN t.data END, totals.n
                FROM visible v JOIN research_agent_task t ON t.id=v.id CROSS JOIN totals
                ORDER BY v.rank, v.seq DESC
            """, (*params, size, page - 1, size, size))
            for topic, task_id, state, updates, source_id, data, total in rows:
                task = read_agent_result(data, task_id, state, topic=topic, report_id=source_id)
                if not task:
                    unverified += 1
                    LOGGER.warning("Skipped an invalid research topic summary")
                    continue
                origin = task.origin
                reading = task.reading if state == "completed" else None
                items.append(AgentTopic(
                    topic=topic, taskId=task_id, status=state, updates=updates, asOf=origin.asOf, reason=origin.reason,
                    headline=reading.headline if reading else None,
                    nextCheck=reading.nextChecks[0].text if reading and reading.nextChecks else None,
                    tracking=task.tracking if reading else None,
                    previousTaskId=origin.previousTaskId, previousHeadline=origin.previousHeadline,
                    issue=task.limitations[-1] if task.limitations and (
                        state in ("failed", "needs_review") or task.retryBlocked == "expired"
                    ) else None,
                    checkResult=task.comparison.result if state == "completed" and task.comparison else None,
                    waitingForEvidence=task.waitingForEvidence, eventWindows=task.eventWindows if reading else [],
                    metricChecks=task.metricChecks if reading else [],
                ))
    pages = max(1, (total + size - 1) // size)
    return AgentTopicPage(items=items, total=total, page=min(page, pages), pages=pages, filter=view, history=history,
                          outcomes=outcomes, reportId=report_id, unverifiedOnPage=unverified)


def _focus(origin: AgentOrigin, fields: dict, refs: list[str], watch: str = "any") -> int:
    signals = [ref for ref in refs if fields[ref]["signal"]]
    disclosures = [ref for ref in refs if fields[ref]["kind"] in ("news", "fundamental")
                   and not fields[ref].get("selection")]
    watched = [ref for ref in refs if watch in ("any", fields[ref]["kind"])]
    focus = signals or disclosures or watched
    if not focus:
        return 0
    lead = fields[focus[0]]
    origin.focusEvidenceIds = focus
    reason = lead["signal"] or ("选股指标更新" if lead.get("selection") else f"{DIRECTIONS.get(lead['kind'], '观察值')}更新")
    origin.reason = f"{origin.reason} · {reason}"
    if origin.previousTaskId:
        origin.trigger = "follow_up"
    elif signals:
        origin.trigger = "signal"
    elif disclosures:
        origin.trigger = "disclosure"
    return 75 if signals else 55 if disclosures else 45 if origin.previousTaskId else 30


def _observation(item: EvidenceItem) -> str:
    # Some feeds replace the ID on a correction. Keep distinct periods and
    # metrics separate, including when they happen to have the same value.
    if item.kind in ("macro", "price") and item.eventDate:
        return key(item.kind, item.source, item.title, item.eventDate, item.unit)
    return item.id


def candidates(report: ResearchReport, now: datetime, *, demo: bool,
               stories: dict[str, list[EvidenceItem]] | None = None, news_only: bool = False,
               article_cursor: int = 0):
    """Only current marks and substantive articles are triggers. Previous marks also exist in report.evidence."""
    if not now - MAX_AGE <= report.createdAt <= now:
        return []
    by_id = {row.id: row for row in report.evidence if (row.source == "demo") == demo
             and (stories is not None or not archived_reference(row)) and usable(row, report.createdAt)}
    groups = defaultdict(list)
    assets = {}
    labels = {}
    for mark in report.marks:
        item = by_id.get(mark.evidenceId)
        if item is None or not valid_mark(mark, item, report.createdAt) or not valid_mark(mark, item, now):
            continue
        topic = mark.id.removesuffix(":intraday")
        groups[topic].append(item)
        assets[topic] = item.instruments
        labels[topic] = mark.name[:70]
    for item in by_id.values():
        if item.kind not in ("news", "fundamental"):
            continue
        if item.kind == "news" and news_available_at(item) < report.createdAt - timedelta(days=7):
            continue
        for topic in item.instruments:
            if not direct_story(topic, item):
                continue
            groups[topic].append(item)
            assets.setdefault(topic, [topic])
            labels.setdefault(topic, topic)
    closes = {mark.evidenceId for mark in report.marks if mark.quality != "delayed"
              and mark.category in ("equity", "crypto") and not mark.id.endswith(":intraday")}
    hits = {ref: SIGNALS[signal.kind] for signal in report.signals for ref in signal.evidenceIds}
    volume = {(topic, ref) for signal in report.signals if signal.kind == "volume"
              for topic in signal.instruments for ref in signal.evidenceIds if ref in closes}
    rows = []
    for topic, items in groups.items():
        additions = (stories or {}).get(topic, [])
        if not demo and additions and topic in assets[topic] and any(row.kind == "price" for row in items):
            # Newer versions replace their own earlier excerpts, never active
            # market marks or structured regulatory disclosures.
            articles = {archived_reference(row).id for row in additions}
            items = [row for row in items if not (ref := archived_reference(row)) or ref.id not in articles
                     or row.material.financials or row.material.outlook]
            items.extend(additions)
            by_id.update({row.id: row for row in additions})
        elif news_only:
            continue
        else:
            additions = []
        # Retain the latest mark(s) even during a dense disclosure cycle so
        # follow-up conditions can still be checked against the closing value.
        marks = [row for row in items if row.kind not in ("news", "fundamental")][:TRIGGERS_PER_TOPIC]
        added_ids = {row.id for row in additions}
        articles = [row for row in items if row.kind in ("news", "fundamental") and row.id not in added_ids]
        articles.sort(key=lambda row: (row.id in hits, row.publishedAt or row.observedAt or report.createdAt),
                      reverse=True)
        extra = additions[:TRIGGERS_PER_TOPIC - len(marks)]
        selected = [*marks, *extra, *articles][:TRIGGERS_PER_TOPIC]
        arrivals = [row for row in extra if int(archived_reference(row).version) > article_cursor]
        if news_only and not arrivals:
            continue
        selected.sort(key=lambda row: (row.id not in hits, row.kind not in ("news", "fundamental")))
        fields = {item.id: {"kind": item.kind, "version": trigger_version(item), "signal": hits.get(item.id),
                            "syndicated": item.kind == "news" and item.source == "yfinance" and item.nature == "report"
                            and not item.filing and not (item.material and (item.material.financials or item.material.outlook)),
                            "backfill": item.id in added_ids and item.source == "yfinance" and item.nature == "report"
                            and bool(item.publishedAt and item.publishedAt <= report.createdAt),
                            "session": item.eventDate.isoformat() if item.kind == "price" and item.eventDate else None,
                            "close": item.id in closes, "volume": (topic, item.id) in volume,
                            "observation": _observation(item),
                            "selection": item.kind == "fundamental" and item.source == "alphapilot"}
                  for item in selected}
        stamp = max((row.observedAt for row in extra), default=report.createdAt)
        origin = AgentOrigin(reportId=report.id, asOf=stamp, topic=topic, instruments=assets[topic],
                             reportAsOf=report.createdAt if extra else None,
                             articleVersions=[archived_reference(row) for row in extra],
                             trigger="baseline", reason=labels[topic], evidenceIds=list(fields))
        fingerprint = key(*sorted(row["version"] for row in fields.values()))
        origin.evidenceFingerprint = key(*sorted(evidence_version(by_id[ref]) for ref in fields))
        priority = _focus(origin.model_copy(), fields, origin.evidenceIds)
        if news_only and all(fields[row.id]["backfill"] for row in arrivals):
            priority = BACKFILL_PRIORITY
        rows.append((topic, priority, _iso(stamp), fingerprint, origin.model_dump_json(), json.dumps(fields)))
    return rows


def _previous(db, topic: str) -> AgentTaskResult | None:
    rows = db.execute("""
        SELECT t.id, o.report_id, t.data FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
        WHERE o.topic=? AND t.status='completed' AND t.isolated=0 ORDER BY o.rowid DESC
    """, (topic,))
    for task_id, report_id, raw in rows:
        task = read_agent_result(raw, task_id, "completed", topic=topic, report_id=report_id)
        if task:
            return task
    return None


def _last_close(db, topic, now):
    """A news-only update cannot reset the most recent closing observation."""
    for task_id, report_id, raw in db.execute("""
        SELECT t.id,o.report_id,t.data FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
        WHERE o.topic=? AND t.status='completed' AND t.isolated=0 AND t.created BETWEEN ? AND ?
        ORDER BY o.rowid DESC
    """, (topic, _iso(now - timedelta(days=7)), _iso(now))):
        task = read_agent_result(raw, task_id, "completed", topic=topic, report_id=report_id)
        if task:
            for item in task.evidence:
                if item.id in task.origin.evidenceIds and item.kind == "price" and item.title.endswith("收盘价"):
                    return item
    return None


def _reviewed_articles(db, topic, changed, fields, now):
    """An article can drop out of the short feed then reappear in a new report."""
    wanted = {ref: fields[ref]["version"] for ref in changed if fields[ref]["kind"] == "news"}
    if not wanted:
        return set()
    matches = db.execute("""
        SELECT t.id,o.report_id,t.data FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
        WHERE o.topic=? AND t.status='completed' AND t.isolated=0 AND t.created BETWEEN ? AND ?
          AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(t.data) THEN t.data END,'$.origin.evidenceIds')
                      WHERE value IN (SELECT value FROM json_each(?)))
        ORDER BY o.rowid DESC
    """, (topic, _iso(now - timedelta(days=7)), _iso(now), json.dumps(list(wanted))))
    seen = set()
    for task_id, report, raw in matches:
        task = read_agent_result(raw, task_id, "completed", topic=topic, report_id=report)
        if task:
            seen.update(item.id for item in task.evidence if item.id in wanted and item.id in task.origin.evidenceIds
                        and trigger_version(item) == wanted[item.id])
        if len(seen) == len(wanted):
            break
    return seen


def _waiting(db, topic, fingerprint):
    row = db.execute("""
        SELECT o.task_id,t.data,o.fingerprint,json_extract(t.data,'$.origin.previousTaskId')
        FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
        WHERE o.rowid=(SELECT max(rowid) FROM research_agent_origin WHERE topic=?) AND t.status='needs_review'
          AND CASE WHEN json_valid(t.data) THEN json_extract(t.data,'$.waitingForEvidence')=1 END
    """, (topic,)).fetchone()
    if row and (row[2] == fingerprint or row[3] and row[2] == key("revision", row[3], fingerprint)):
        return row[:2]
    return None


def _supplement(engine, rows, now, *, demo):
    """Check for newly available comparisons outside the planner's write lock."""
    if not rows:
        return rows
    with engine.store.connect() as db:
        waiting = {row[0]: match for row in rows if (match := _waiting(db, row[0], row[3]))}
    for i, (topic, priority, stamp, fingerprint, raw, kinds) in enumerate(rows):
        if topic not in waiting:
            continue
        task_id, data = waiting[topic]
        try:
            blocked = AgentTaskResult.model_validate_json(data)
            origin = AgentOrigin.model_validate_json(raw)
            if blocked.id == task_id and (probe := recover_comparison(engine, origin, blocked, now, demo=demo)):
                origin.recovery = probe
                rows[i] = (topic, max(priority, 45), stamp, fingerprint, origin.model_dump_json(), kinds)
        except ValueError:
            LOGGER.warning("Could not validate an archived comparison")
    return rows


def _resolved_sources(db, now):
    # A newer assignment, explicit cancellation or a newer pending report wins.
    return db.execute("""
        SELECT t.id,t.data,t.request,s.version,s.data,o.topic,o.report_id
        FROM research_agent_task t JOIN research_agent_origin o ON t.id=o.task_id
        JOIN research_agent_source s ON s.rowid=(
            SELECT max(rowid) FROM research_agent_source WHERE report_id=o.report_id AND topic=o.topic)
        JOIN research_report r ON r.id=o.report_id
        WHERE t.status='needs_review' AND t.isolated=0 AND t.worker_id IS NULL AND r.created BETWEEN ? AND ?
          AND o.rowid=(SELECT max(rowid) FROM research_agent_origin WHERE topic=o.topic)
          AND NOT EXISTS(SELECT 1 FROM research_agent_pending WHERE topic=o.topic)
          AND CASE WHEN json_valid(t.data) AND json_valid(s.data)
              THEN json_extract(t.data,'$.waitingForEvidence')=1
              AND json_extract(t.data,'$.steps[0].output.packet.check.state')='conflict'
              AND json_extract(s.data,'$.check.state')='matched' END
        ORDER BY t.priority DESC,t.created
    """, (_iso(now - MAX_AGE), _iso(now)))


def _resume_sources(db, now, available):
    from .research_agent_source_check import SourcePacket
    for task_id, raw, request, version, data, topic, report_id in _resolved_sources(db, now).fetchmany(available):
        try:
            task = AgentTaskResult.model_validate_json(raw)
            query = AgentTaskRequest.model_validate_json(request)
            packet = SourcePacket.model_validate_json(data)
            origin = task.origin
            step, = task.steps
            anchor_id, = step.evidenceIds
            anchor, = [item for item in task.evidence if item.id == anchor_id]
            if (task.id != task_id or task.status != "needs_review" or task.retryBlocked
                    or not origin or (origin.topic, origin.reportId) != (topic, report_id)
                    or step.tool != "verify_source" or step.requestedBy != "system"
                    or query.scopes != ["public"] or query.question != task.question or query.template != task.template
                    or anchor_id not in origin.evidenceIds or not packet.validate_for(anchor, topic, report_id)
                    or packet.version() != version or not task.createdAt <= packet.check.checkedAt <= now):
                continue
        except (TypeError, ValueError):
            continue
        task.status = "queued"
        task.waitingForEvidence = False
        task.limitations = ["上次核对冲突，已取得匹配读数，重新验证原任务。"]
        db.execute("UPDATE research_agent_task SET status='queued',data=?,available_at=? WHERE id=?",
                   (task.model_dump_json(), _iso(now), task_id))
        yield task


def _queue(db, now, model: str, capacity: int, earliest: datetime, *, resume_sources=False) -> list[AgentTaskResult]:
    expire_stale_queue(db, now)
    db.execute("DELETE FROM research_agent_pending WHERE observed < ?", (_iso(now - MAX_AGE),))
    available = capacity - db.execute("""
        SELECT count(*) FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
        WHERE t.status IN ('queued','running')
    """).fetchone()[0]
    queued = []
    if available <= 0:
        return queued
    if resume_sources and earliest <= now:
        queued.extend(_resume_sources(db, now, available))
        available -= len(queued)
    pending = db.execute("""
        SELECT topic,fingerprint,origin,kinds,coalesce(first_seen,observed) FROM research_agent_pending AS p
        WHERE NOT EXISTS (
            SELECT 1 FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
            WHERE o.topic=p.topic AND t.status IN ('running','queued')
        ) ORDER BY priority DESC, observed, topic
    """).fetchall()
    # A report-wide signal may be unchanged, and a low-ranked baseline can
    # resolve an outstanding check. Rank only after comparing each assignment.
    ranked = []
    discard = set()
    for topic, fingerprint, raw, kinds, since in pending:
        try:
            origin = AgentOrigin.model_validate_json(raw)
            fields = json.loads(kinds)
            waiting_since = datetime.fromisoformat(since)
            if waiting_since.tzinfo is None:
                raise ValueError
            if (origin.topic != topic or set(origin.evidenceIds) != set(fields)
                    or any(not isinstance(fields[ref][name], str) for ref in fields for name in ("kind", "version"))
                    or any(row.get("session") is not None and not isinstance(row["session"], str)
                           for row in fields.values())
                    or any(fields[ref]["signal"] not in (None, *SIGNALS.values()) for ref in fields)
                    or key(*sorted(row["version"] for row in fields.values())) != fingerprint
                    or not db.execute("SELECT 1 FROM research_report WHERE id=?", (origin.reportId,)).fetchone()):
                raise ValueError
        except (KeyError, TypeError, ValueError, RecursionError):
            db.execute("DELETE FROM research_agent_pending WHERE topic=?", (topic,))
            LOGGER.warning("Invalid research candidate skipped. Original report retained")
            continue
        # A newly indexed story cannot renew an expired market snapshot.
        # Keep candidates replaceable when they would expire before the
        # provider accepts another call. A change of service may unblock them.
        anchor = origin.reportAsOf or origin.asOf
        if now - MAX_AGE <= anchor < earliest - MAX_AGE:
            continue
        discard.add(topic)
        if anchor < now - MAX_AGE or origin.asOf > now:
            continue
        if recovery := origin.recovery:
            blocked = _waiting(db, topic, fingerprint)
            if not blocked or blocked[0] != recovery.taskId:
                continue
            # At most one automatic supplement per stalled assignment, including after a restart.
            fingerprint = key("supplement", fingerprint, recovery.taskId)
        duplicate = db.execute("SELECT task_id FROM research_agent_origin WHERE topic=? AND fingerprint=?",
                               (topic, fingerprint)).fetchone()
        if duplicate and (recovery or db.execute(
            "SELECT task_id FROM research_agent_origin WHERE topic=? ORDER BY rowid DESC LIMIT 1", (topic,),
        ).fetchone() == duplicate):
            continue
        previous = _previous(db, topic)
        changed = origin.evidenceIds
        watch = "any"
        condition_due = []
        event_due = []
        retest_due = []
        if previous:
            if previous.origin.asOf > origin.asOf:
                continue
            prior = [item for item in previous.evidence if item.id in previous.origin.evidenceIds]
            if (not recovery and any(row.get("close") for row in fields.values())
                    and not any(item.kind == "price" and item.title.endswith("收盘价") for item in prior)
                    and (last_close := _last_close(db, topic, now))):
                prior.append(last_close)
            versions = {trigger_version(item) for item in prior}
            changed = [ref for ref in changed if fields[ref]["version"] not in versions]
            if not recovery and (seen := _reviewed_articles(db, topic, changed, fields, now)):
                changed = [ref for ref in changed if ref not in seen]
            if duplicate:
                # A -> B -> A is a real correction to the last published value.
                # A withdrawn article reappearing alone is not. Scope a return to
                # its baseline so failures and cancellations still deduplicate.
                observations = {_observation(item) for item in prior}
                if not any(fields[ref].get("observation", ref) in observations for ref in changed):
                    continue
                fingerprint = key("revision", previous.id, fingerprint)
                if db.execute("SELECT 1 FROM research_agent_origin WHERE topic=? AND fingerprint=?",
                              (topic, fingerprint)).fetchone():
                    continue
            watch = previous.tracking.watch
            condition = previous.tracking.condition
            event_due = [ref for ref in changed if fields[ref].get("close") and any(
                outstanding_event(e, origin.asOf) and (fields[ref].get("session") or "") >= e.endDate.isoformat()
                for e in previous.eventWindows
            )]
            metric = outstanding_metric(previous)
            retest_due = [ref for ref in changed if fields[ref].get("close") and metric
                          and (fields[ref].get("session") or "") > metric.eventDate.isoformat()]
            if condition:
                base = next(item for item in previous.evidence if item.id == condition.evidenceId)
                condition_due = [ref for ref in changed if fields[ref]["kind"] == base.kind and (
                    base.kind != "price" or fields[ref].get("close") and
                    (fields[ref].get("session") or "") > base.eventDate.isoformat() and
                    (not condition.targetDate or fields[ref]["session"] >= condition.targetDate.isoformat())
                )]
            if condition and condition.targetDate and not recovery:
                # Avoid repeatedly asking for a verdict before the designated close.
                # Signals, new disclosures and same-day corrections can still interrupt.
                changed = [ref for ref in changed if (
                    ref in event_due or ref in retest_due or fields[ref]["kind"] != "price" or fields[ref]["signal"]
                    or fields[ref].get("session") == base.eventDate.isoformat()
                    or (fields[ref].get("session") or "") >= condition.targetDate.isoformat()
                )]
            origin.previousTaskId = previous.id
            origin.previousHeadline = previous.reading.headline
            origin.previousCheck = previous.reading.nextChecks[0].text
            origin.newEvidenceIds = changed
        elif duplicate:
            continue
        # Neither expiry alone nor an unchanged signal can override a specific watch.
        priority = _focus(origin, fields, changed, watch)
        if previous and changed and not recovery and all(fields[ref].get("backfill") for ref in changed):
            priority = BACKFILL_PRIORITY
            origin.reason = origin.reason.removesuffix("公告或新闻正文更新") + "补录新闻正文"
        if condition_due:
            priority = max(priority, 65)
            origin.reason += " · 方向核查"
        if event_due:
            if not priority:
                priority = _focus(origin, fields, event_due, "price")
            priority = max(priority, 55)
            origin.reason += " · 公告后复盘"
        if retest_due:
            if not priority:
                priority = _focus(origin, fields, retest_due, "price")
            priority = max(priority, 60)
            origin.reason += " · 指标复测"
        if due := condition_due + event_due + retest_due:
            origin.focusEvidenceIds = list(dict.fromkeys([*due, *origin.focusEvidenceIds]))
        if previous and changed and not recovery and not due:
            backfill = priority == BACKFILL_PRIORITY
            pure_news = all(fields[ref].get("syndicated") and not fields[ref]["signal"] for ref in changed)
            # Let the first new article through. Batch subsequent syndicated
            # items against the last assignment, never against the last arrival.
            if backfill or pure_news and previous.createdAt > now - NEWS_BATCH:
                recent = db.execute("""
                    SELECT count(*) FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
                    WHERE o.topic=? AND t.status='completed' AND t.isolated=0 AND t.created>?
                """, (topic, _iso(now - (BACKFILL_BATCH if backfill else NEWS_BATCH)))).fetchone()[0]
                if recent >= (1 if backfill else 2):
                    discard.remove(topic)
                    continue
        if not priority:
            continue
        origin.volumeSignal = any(fields[ref].get("volume") for ref in changed)
        if origin.volumeSignal and SIGNALS["volume"] not in origin.reason:
            origin.reason += " · " + SIGNALS["volume"]
        if recovery:
            priority = max(priority, 45)
            origin.reason += " · 已补齐对照"
        # Coalescing retains first_seen across replacements and restarts.
        bonus = max(0, (now - waiting_since) // AGE_STEP) * 5
        if bonus:
            priority = min(85, priority + bonus)
            origin.reason += " · 等待提级"
        ranked.append((priority, waiting_since, topic, fingerprint, origin))
        discard.remove(topic)
    ranked.sort(key=lambda row: (-row[0], row[1], row[2]))
    for priority, _, topic, fingerprint, origin in ranked[:available]:
        discard.add(topic)
        question = (f"{origin.reason}。新证据是否支持上次判断？核验上次检查项，指出反证与下一项验证条件。"
                    if origin.previousTaskId else f"{origin.reason}。最值得跟踪的变化是什么？找出反例，提出可验证的下一步。")
        request = AgentTaskRequest(question=question, priority=priority, scopes=["public"])
        task = AgentTaskResult(id=uuid4().hex, createdAt=now, question=question, status="queued",
                               model=model, priority=priority, rounds=0, toolCalls=0, origin=origin)
        db.execute("""
            INSERT INTO research_agent_task(id,created,status,data,request,priority,available_at)
            VALUES(?,?,'queued',?,?,?,?)
        """, (task.id, _iso(now), task.model_dump_json(), request.model_dump_json(), priority, _iso(now)))
        db.execute("INSERT INTO research_agent_origin(task_id,topic,fingerprint,report_id) VALUES(?,?,?,?)",
                   (task.id, topic, fingerprint, origin.reportId))
        queued.append(task)
    db.executemany("DELETE FROM research_agent_pending WHERE topic=?", ((topic,) for topic in discard))
    return queued


def scan(engine, now: datetime, capacity: int, *, demo: bool) -> list[AgentTaskResult] | None:
    """Process one durable batch. None requests another pass before dispatching any pending subjects."""
    store = engine.store
    provider = provider_for(engine)
    if store.read_only or not engine.automatic or not provider:
        return []
    now = now.astimezone(UTC)
    include_news = not demo and _news_enabled(engine)
    collector = getattr(engine, "acquisition", None)
    resume_sources = bool(not demo and collector and collector.enabled())
    news_only = False
    cursor_sql = "SELECT last_report,article_seq FROM research_agent_control WHERE id=1"
    with store.connect() as db:
        options = policy(db, engine)
        if options.paused or provider == "acp" and not options.allowAcp:
            return []
        last = db.execute(cursor_sql).fetchone()
        after = last[0] if last else None
        seen = last[1] if last else 0
        through = db.execute("SELECT coalesce(max(seq),0) FROM news_version WHERE captured<=?",
                             (now.isoformat(),)).fetchone()[0] if include_news else seen
        params = (_iso(now - MAX_AGE), _iso(now))
        if after:
            reports = db.execute("""
                SELECT id,data FROM research_report WHERE created BETWEEN ? AND ?
                AND rowid > COALESCE((SELECT rowid FROM research_report WHERE id=?),0)
                ORDER BY rowid LIMIT ?
            """, (*params, after, REPORT_BATCH)).fetchall()
        else:
            reports = db.execute("""
                SELECT id,data FROM research_report WHERE created BETWEEN ? AND ? ORDER BY rowid DESC LIMIT 1
            """, params).fetchall()
        if after and through > seen and not reports:
            reports = db.execute("SELECT id,data FROM research_report WHERE id=? AND created BETWEEN ? AND ?",
                                 (after, *params)).fetchall()
            news_only = True
        if (not reports and not db.execute("SELECT 1 FROM research_agent_pending LIMIT 1").fetchone()
                and not has_stale_queue(db, now)
                and not (resume_sources and _resolved_sources(db, now).fetchone())):
            return []
        latest = db.execute("""
            SELECT id FROM research_report WHERE created BETWEEN ? AND ? ORDER BY rowid DESC LIMIT 1
        """, params).fetchone() if include_news and reports else None
    batch = []
    for report_id, raw in reports:
        try:
            report = ResearchReport.model_validate_json(raw)
            if report.id != report_id or len({row.id for row in report.evidence}) != len(report.evidence):
                raise ValueError
            stories = {} if include_news else None
            if latest and through and report_id == latest[0]:
                topics = {mark.id.removesuffix(":intraday") for mark in report.marks
                          if mark.category in ("equity", "crypto")}
                stories = new_articles(store, topics, report.createdAt, now, through)
            rows = candidates(report, now, demo=demo, stories=stories, news_only=news_only, article_cursor=seen)
            batch.append((report_id, _supplement(engine, rows, now, demo=demo)))
        except ValueError:
            # Advance the cursor past a bad snapshot, leaving it untouched for diagnosis.
            LOGGER.warning("Cannot plan from an invalid research report")
            batch.append((report_id, []))
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if (policy(db, engine) != options or provider != provider_for(engine) or not engine.automatic
                or include_news != (not demo and _news_enabled(engine)) or db.execute(cursor_sql).fetchone() != last):
            return []
        if latest and latest[0] == reports[-1][0] and db.execute("""
            SELECT 1 FROM research_report WHERE created BETWEEN ? AND ?
            AND rowid > (SELECT rowid FROM research_report WHERE id=?) LIMIT 1
        """, (*params, latest[0])).fetchone():
            return None
        for report_id, rows in batch:
            db.executemany(f"""
                INSERT INTO research_agent_pending(topic,priority,observed,fingerprint,origin,kinds,first_seen)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(topic) DO UPDATE SET
                    priority=CASE WHEN excluded.priority={BACKFILL_PRIORITY} THEN research_agent_pending.priority
                                  ELSE excluded.priority END, observed=excluded.observed,
                    fingerprint=excluded.fingerprint, origin=excluded.origin, kinds=excluded.kinds
                WHERE excluded.observed >= research_agent_pending.observed
            """, ((*row, _iso(now)) for row in rows))
            if news_only:
                db.execute("UPDATE research_agent_control SET scanned=?,article_seq=? WHERE id=1", (_iso(now), through))
            else:
                db.execute("""
                    INSERT INTO research_agent_control(id,last_report,scanned,topics,article_seq) VALUES(1,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET last_report=excluded.last_report, scanned=excluded.scanned,
                        topics=excluded.topics,article_seq=excluded.article_seq
                """, (report_id, _iso(now), len(rows), through))
        # A newer publication can arrive while the batch is being validated. Commit the
        # coalesced subjects and yield the store lock to workers between batches. Never
        # dispatch an intermediate version from a backlog ahead of newer evidence.
        cursor = reports[-1][0] if reports else after
        if cursor and db.execute("""
            SELECT 1 FROM research_report WHERE created BETWEEN ? AND ?
            AND rowid > (SELECT rowid FROM research_report WHERE id=?) LIMIT 1
        """, (*params, cursor)).fetchone():
            return None
        model = engine.local_model or engine.acp_agent_model
        blocked = active_backoff(db, model, now)
        earliest = datetime.fromisoformat(blocked[0]) if blocked else now
        return _queue(db, now, model.name, capacity, earliest, resume_sources=resume_sources)
