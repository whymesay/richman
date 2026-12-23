"""Durable, event-driven research. Only validated public numbers travel between sessions."""
from datetime import date, datetime, timedelta, UTC
import sqlite3
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter

from .models import UtcDatetime
from . import research_agent_web as web
from .research_agent_cli import SUPPORTED
from .research_agent_models import MAX_AGENT_STEPS, PROPOSALS, proposal_fact, test_hit
from .research_agent_models import CONTEXT_TOPICS, GRID_REVIEWS, FirstUpdate, Opportunity, ScreenGap, Outcome, PendingEvidence, PriorPoint, Tool, WatchRange
from .research_agent import Continuation, Investigation, choices, collect, newest, recovered_forecast, recovered_region, requestable, snapshot, window_packet
from .research_agent_positions import SIDE_TOPICS
from .research_agent_series import Companion, SeriesComparison, aligned_companions, companions
from .research_agent_series import comparable, compare, history, observation_key
from .research_claude import AttemptUsage, ClaudeConfig, ClaudeError, FailureStage, TIMEOUT, analyze, read_saved
from .research_public import PublicFact
from .research_public_packets import TOPICS
from .research_radar_balance import CONVERSION_TOPICS
from .research_radar_signals import Lead
from .research_radar_store import active, count, family_wait, model_guard, policy


def enabled(config: ClaudeConfig) -> bool:
    return SUPPORTED and config.agent_enabled


class Checkpoint(BaseModel):
    fact: PublicFact
    direction: Literal["increase", "decrease", "unchanged"]
    matched: bool


class Observation(Checkpoint):
    detectedAt: UtcDatetime


class ProgressStep(BaseModel):
    at: UtcDatetime
    tool: Tool
    topic: str = Field(pattern=r"^[A-Za-z0-9.]{2,32}$")
    outcome: Outcome | Literal["pending"]
    observations: int = Field(ge=0, le=10)


class ToolCount(BaseModel):
    tool: Tool
    outcome: Outcome | Literal["pending"]
    calls: int = Field(ge=1)
    observations: int = Field(ge=0)


class ToolActivity(BaseModel):
    webWindow: web.Window
    steps: list[ToolCount]


def tool_activity(db, now, plan):
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    steps = []
    # Count the latest state of each position, including unfinished and failed
    # sessions. Never infer a network attempt or a payment from these logs.
    for tool, outcome, calls, observations in db.execute("""
            SELECT l.tool,l.outcome,count(*),sum(l.amount)
            FROM radar_agent_log l JOIN radar_agent_run r ON r.id=l.report
            WHERE l.stamp BETWEEN ? AND ? AND r.started<=l.stamp
                AND l.position BETWEEN 1 AND ? AND l.amount BETWEEN 0 AND 10
            GROUP BY l.tool,l.outcome ORDER BY count(*) DESC,l.tool,l.outcome""",
            (start.isoformat(), now.astimezone(UTC).isoformat(), MAX_AGENT_STEPS)):
        try:
            steps.append(ToolCount(tool=tool, outcome=outcome, calls=calls, observations=observations))
        except ValueError:
            continue
    return ToolActivity(webWindow=web.window(db, now, plan), steps=steps)


def _progress(db, report, now):
    values = []
    for stamp, tool, topic, outcome, size in db.execute(
            """SELECT stamp,tool,topic,outcome,amount FROM radar_agent_log
               WHERE report=? AND stamp<=? AND position BETWEEN 1 AND ? ORDER BY position""",
            (report, now.isoformat(), MAX_AGENT_STEPS)):
        try:
            values.append(ProgressStep(at=stamp, tool=tool, topic=topic, outcome=outcome, observations=size))
        except ValueError:
            continue
    return values


def _log(store, report, clock, pos, tool, topic, outcome, size):
    # This view of work in flight must never hold raw tool inputs, a URL, or prose.
    try:
        entry = ProgressStep(at=clock().astimezone(UTC), tool=tool, topic=topic, outcome=outcome, observations=size)
        with store.connect() as db:
            db.execute("PRAGMA busy_timeout=250")
            db.execute("""INSERT INTO radar_agent_log VALUES(?,?,?,?,?,?,?)
                          ON CONFLICT(report,position) DO UPDATE SET stamp=excluded.stamp,
                              outcome=excluded.outcome, amount=excluded.amount""",
                       (report, pos, entry.at.isoformat(), tool, topic, outcome, size))
    except (sqlite3.Error, ValueError, OSError):
        # A missing progress update must not interrupt a paid session.
        return


class SourceRequest(BaseModel):
    topic: str
    sourceName: str
    receivedAt: UtcDatetime | None
    dueAt: UtcDatetime | None


def _failure(status, usage) -> FailureStage:
    if usage and usage.stage:
        return usage.stage
    return {
        "claude_invalid_citations": "citations",
        "claude_invalid_response": "response",
        "claude_timeout": "timeout",
        "claude_call_limit": "budget",
        "running": "interrupted",
    }.get(status, "gateway")


class StudyCost(BaseModel):
    calls: int
    published: int
    unpriced: int
    estimatedUsd: float | None


def _study_costs(db, events, now):
    # Scope by event, not the 100-row display window. Failed calls can still be billed.
    if not events:
        return {}
    params = ",".join("?" for _ in events)
    rows = db.execute(f"""
        WITH attempts AS (
            SELECT r.event, r.published, c.actual_micros
            FROM radar_agent_run r
            JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
            WHERE r.event IN ({params}) AND r.started<=?
            UNION ALL
            -- Earlier single-shot reports predate radar_agent_run. Count a debit
            -- only against the event that paid for it, never a cached reuse.
            SELECT d.source, CASE WHEN c.state='ok' THEN c.started END, c.actual_micros
            FROM radar_debit d JOIN claude_research_call c ON c.id=d.id AND c.cache_key=d.cache_key
            WHERE d.kind='model' AND d.source IN ({params}) AND c.started<=?
              AND NOT EXISTS(SELECT 1 FROM radar_agent_run r WHERE r.id=d.id)
        )
        SELECT event, count(*), count(published), count(*)-count(actual_micros), sum(actual_micros)
        FROM attempts GROUP BY event
    """, (*events, now.isoformat(), *events, now.isoformat()))
    return {key: StudyCost(calls=calls, published=published, unpriced=missing,
                           estimatedUsd=micros / 1e6 if micros is not None else None)
            for key, calls, published, missing, micros in rows}


class GridSlot(BaseModel):
    hour: UtcDatetime
    demand: float | None
    forecast: float | None
    dominion: float | None


def _grid_slots(db, lead, now):
    from .research_grid_replay import read_hours
    if lead.topic not in ("grid", "gridDemand") or lead.observedAt > now:
        return []
    try:
        grid, dom = read_hours(db, now)
    except (ValueError, TypeError):
        return []
    slots = []
    for n in reversed(range(6)):
        at = lead.observedAt - timedelta(hours=n)
        point = grid.get(at, {})
        slots.append(GridSlot(hour=at, demand=point.get("D"), forecast=point.get("DF"), dominion=dom.get(at)))
    return slots


class CrossStatus(BaseModel):
    topic: str
    trigger: Literal["increase", "decrease"]
    baseline: PublicFact
    latest: Checkpoint | None
    dueAt: UtcDatetime | None
    receivedAt: UtcDatetime | None
    consumed: bool


class Mission(BaseModel):
    companions: list[Companion] = Field(default_factory=list, max_length=3)
    recoveredTopic: str | None = None
    watchRange: WatchRange | None = None
    sharedBaselineId: str | None = None
    crossWatch: CrossStatus | None = None
    gridSlots: list[GridSlot] = Field(default_factory=list, max_length=6)
    studyCost: StudyCost
    failureStage: FailureStage | None = None
    opportunity: Opportunity | None
    opportunityGap: ScreenGap | None = None
    progress: list[ProgressStep]
    sourceRequest: SourceRequest | None
    alsoWaiting: list[SourceRequest] = Field(default_factory=list)
    proposedBy: str | None
    pursueEvent: str | None
    pursueTopic: str | None
    eventId: str
    title: str
    startedAt: UtcDatetime
    reportId: str
    previousId: str | None
    recoveryOf: str | None = None
    state: Literal["running", "waiting", "changed", "resumed", "failed", "ended"]
    mode: Literal["automatic", "manual"]
    detectedAt: UtcDatetime | None
    checkpoint: Checkpoint | None
    firstObservation: Observation | None
    changes: list[Observation]
    reviewAfter: UtcDatetime | None
    failedThrough: date | None
    model: str | None
    estimatedUsd: float | None
    inputTokens: int | None
    outputTokens: int | None
    verdict: str | None
    comparison: str | None
    watch: PublicFact | None
    watchTopic: str | None
    trigger: str | None
    turns: int | None
    tools: list[str]
    timeline: list[PublicFact]
    localSeries: SeriesComparison | None
    nextCheck: UtcDatetime | None
    sourceName: str | None
    sameDayRevision: bool


def _eligible(lead, now):
    # A short alert can have a longer follow-up window, but never keep a stale
    # thesis alive indefinitely or use it after a replacement or withdrawal.
    duration = {"market": 14, "grid": 2, "earnings": 150, "rates": 30, "flows": 150}
    if lead.topic == "weekReview":
        from .research_weekly import next_open, next_window
        return lead.observedAt <= now < next_open(next_window(lead.observedAt.date())[1])
    if lead.topic == "inflation":
        return lead.observedAt <= now < lead.expiresAt
    days = 30 if lead.topic == "nuclearSupply" else duration.get(lead.category, 7)
    return lead.observedAt <= now < lead.observedAt + timedelta(days=days)


def _rows(db, now, *, current):
    sql = """SELECT r.event,r.id,coalesce(b.original,r.parent),r.mode,r.started,r.detected,
                    coalesce((SELECT checkpoint FROM radar_agent_change
                              WHERE report=r.id ORDER BY detected DESC LIMIT 1),r.checkpoint),e.payload,
                    CASE WHEN EXISTS (SELECT 1 FROM radar_event later
                                     WHERE later.family=e.family AND later.opened>e.opened)
                         THEN 'superseded' ELSE e.reason END AS lifecycle,
                    c.state,c.packet,c.result,c.actual_micros,
                    EXISTS(SELECT 1 FROM radar_agent_run child
                           LEFT JOIN radar_agent_attempts attempt ON attempt.report=child.id
                           JOIN claude_research_call outcome ON outcome.id=child.id
                           WHERE child.event=r.event AND child.started<=?
                             AND coalesce(attempt.original,child.parent)=r.id
                             AND (attempt.report IS NULL OR outcome.state='ok'
                                  OR (outcome.state='running' AND child.started>=?))) AS continued
             FROM radar_agent_run r JOIN radar_event e ON e.id=r.event
             LEFT JOIN radar_agent_attempts b ON b.report=r.id
             JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
             WHERE r.started<=? """
    if current:
        sql += """ AND c.state='ok' AND r.published IS NOT NULL AND NOT continued
                  AND (lifecycle IS NULL OR lifecycle='expired') AND e.call_id=r.id
                  ORDER BY r.started"""
    else:
        sql += " ORDER BY r.started DESC LIMIT 100"
    cutoff = now - timedelta(seconds=TIMEOUT + 30)
    return db.execute(sql, (now.isoformat(), cutoff.isoformat(), now.isoformat())).fetchall()


def _latest_attempt(db, original, now):
    """SQL parent links serialize attempts. Only a valid publication can replace the model's baseline."""
    row = db.execute("""
        SELECT b.report,b.as_of,r.started FROM radar_agent_attempts b
        JOIN radar_agent_run r ON r.id=b.report
        WHERE b.original=? AND r.started<=? ORDER BY b.as_of DESC,r.started DESC,r.rowid DESC LIMIT 1
    """, (original, now.isoformat())).fetchone()
    return (row[0], date.fromisoformat(row[1]), datetime.fromisoformat(row[2])) if row else None


def _unpack(row):
    key, call, parent, mode, started, detected, raw, payload, reason, status, packet, result, cost, child = row
    lead = Lead.model_validate_json(payload)
    if (lead.key() != key or not lead.packet or lead.packet.demo
            or lead.packet.evidence_issue(datetime.fromisoformat(started))):
        raise ValueError("invalid_mission")
    if status != "ok":
        return lead, None, None
    _, answer, _ = read_saved((call, started, packet, result), lead.packet)
    if not answer.agent or (answer.agent.recoveryOf or answer.agent.previousId) != parent:
        raise ValueError("invalid_trace")
    trace = answer.agent
    watch = trace.evidence[int(trace.watchRef[1:]) - 1]
    return lead, answer, watch


def providers_for(topic):
    if topic == "ticResidual":
        return ("tic",)
    if topic == "muCash":
        return ("micron_ir",)
    if topic == "chipTape":
        return ("chips",)
    if topic in CONVERSION_TOPICS:
        return (TOPICS[CONVERSION_TOPICS[topic]][0],)
    if topic == "pjmWindow":
        return ("grid", "dom")
    if topic == "pjmRegion":
        return ("dom",)
    if topic in SIDE_TOPICS:
        return ("cftc",)
    if topic.startswith("pjm.") or topic in ("pjmForecast", "pjmEarly") or topic in GRID_REVIEWS:
        return ("grid",)
    if topic in ("funding", "sofrBand"):
        return ("funding",)
    return ("treasury", "tips") if topic == "realRates" else (TOPICS[topic][0],)


def requested_topic(lead, trace):
    if trace:
        if lead.topic == "gridDemand" and not trace.previousId and trace.pendingGrid in (None, "pjmForecast"):
            # Older initial reports only recorded the first missing source.
            seen = {item.topic for item in trace.evidence}
            if "pjmForecast" not in seen:
                return "pjmForecast" if "pjmRegion" in seen else "pjmWindow"
        if trace.pendingGrid and lead.topic in ("gridDemand", "grid"):
            return trace.pendingGrid
        if (lead.topic == "grid" and not trace.previousId
                and not any(item.topic == "pjmRegion" for item in trace.evidence)):
            return "pjmRegion"
    return None


def requests_for(lead, answer):
    if not answer or not (trace := answer.agent):
        return ()
    grid = requested_topic(lead, trace)
    allowed = {t for t in choices(lead.topic) if requestable(t)}
    pending = {grid: answer.createdAt} if grid else {}
    for item in trace.carried:
        if (item.topic == grid or item.topic in allowed) and lead.observedAt <= item.requestedAt <= answer.createdAt:
            pending[item.topic] = item.requestedAt
    for step in trace.steps:
        if step.tool == "web_fetch" and step.outcome == "queued" and not step.refs and step.topic in allowed:
            pending.setdefault(step.topic, answer.createdAt)
    return tuple(PendingEvidence(topic=name, requestedAt=at) for name, at in pending.items())


def _source_info(topic, feeds, received=None):
    sources = providers_for(topic)
    matched = [f for f in feeds if f.key in sources]
    due = min((f.dueAt for f in matched if f.dueAt), default=None)
    name = {"muCash": "美光 · 本季现金流量表", "pjmEarly": "EIA · PJM 后续实测", **{key: "EIA · PJM 后续实测" for key in GRID_REVIEWS},
            "pjmRegion": "EIA · Dominion", "pjmForecast": "EIA · PJM",
            "pjmWindow": "EIA · PJM 与 Dominion"}.get(topic)
    return SourceRequest(topic=topic, sourceName=name or (matched[0].name if matched else TOPICS[topic][1]),
                         receivedAt=received, dueAt=due)


def source_requests(db, lead, answer, feeds, now):
    pending = requests_for(lead, answer)
    if not answer or not answer.agent or (not pending and lead.topic not in ("gridDemand", "MU")):
        return []
    row = db.execute("SELECT topic,received FROM radar_agent_supply WHERE report=? AND received<=?",
                     (answer.id, now.isoformat())).fetchone()
    items = []
    if row and (row[0] == "pjmEarly" or row[0] in GRID_REVIEWS) and lead.topic == "gridDemand":
        items.append(_source_info(row[0], feeds, row[1]))
    if row and row[0] == "muCash" and lead.topic == "MU":
        items.append(_source_info(row[0], feeds, row[1]))
    for item in pending:
        topic = item.topic
        if row and (row[0] == topic or topic == "pjmWindow" and row[0] in ("pjmForecast", "pjmRegion")):
            items.insert(0, _source_info(row[0], feeds, row[1]))
            if topic == "pjmWindow" and row[0] != topic:
                other = "pjmForecast" if row[0] == "pjmRegion" else "pjmRegion"
                if other not in _consumed(db, answer.id):
                    items.append(_source_info(other, feeds))
        else:
            items.append(_source_info(topic, feeds))
    return items


def source_request(db, lead, answer, feeds, now):
    return next(iter(source_requests(db, lead, answer, feeds, now)), None)


def secondary(lead, trace):
    if trace and trace.crossWatch:
        item = trace.evidence[int(trace.crossWatch.ref[1:]) - 1]
        if item.topic in choices(lead.topic):
            return item
    return None


def _second_check(store, batch, answer, item, now):
    from .research_agent import _slim
    if not store or not batch:
        return None
    packet = snapshot(store, batch, item.topic, now)
    check = _checkpoint(item, answer.agent.crossWatch.trigger, packet, now)
    if not check or check.fact.date > now.date() or check.fact not in _slim(packet, item.topic):
        return None
    # Revisions and ambiguous rows are not a new observation.
    if any(comparable(f, item.fact) and (
            f.date == item.fact.date and f.value != item.fact.value
            or f.date == check.fact.date and f != check.fact) for f in packet.facts):
        return None
    keys = providers_for(item.topic)
    if keys == ("funding",):
        row = batch.db.execute("SELECT fetched FROM radar_source WHERE source='funding'").fetchone()
        stamps = [datetime.fromisoformat(row[0])] if row and row[0] else []
    else:
        stamps = [batch.get(store, key, now)[1].fetchedAt for key in keys]
    if not any(at and answer.createdAt < at <= now and check.fact.date <= at.date() for at in stamps):
        return None
    return check


def _cross_status(db, lead, answer, store, batch, feeds, now):
    if not answer or not (item := secondary(lead, answer.agent)):
        return None
    used = item.topic in _consumed(db, answer.id)
    point = _second_check(store, batch, answer, item, now)
    due = [f.dueAt for f in feeds if f.key in providers_for(item.topic) and f.dueAt]
    receipt = db.execute("SELECT received FROM radar_agent_supply WHERE report=? AND topic=? AND received<=?",
                         (answer.id, item.topic, now.isoformat())).fetchone()
    return CrossStatus(topic=item.topic, trigger=answer.agent.crossWatch.trigger, baseline=item.fact,
                       latest=point, dueAt=min(due) if due else None,
                       receivedAt=receipt[0] if receipt and point and point.matched else None, consumed=used)


def tracked_observations(db, now, exclude):
    # Pass only the overlap flag on an already returned public X reference.
    keys = set()
    for row in _rows(db, now, current=True):
        if row[0] == exclude:
            continue
        try:
            lead, answer, watch = _unpack(row)
            if not watch or not _eligible(lead, now):
                continue
            keys.add(observation_key(watch.topic, watch.fact))
            second = secondary(lead, answer.agent)
            if second and second.topic not in _consumed(db, answer.id):
                keys.add(observation_key(second.topic, second.fact))
        except (ValueError, ClaudeError, TypeError, RecursionError, KeyError, IndexError):
            continue
    return frozenset(keys)


def watched_sources(db, now, config):
    """Prioritize only validated, active subscriptions to the built-in sources."""
    if not enabled(config):
        return set()
    keys = set()
    for row in _rows(db, now, current=True):
        try:
            lead, answer, watch = _unpack(row)
            if _eligible(lead, now):
                keys.update(providers_for(watch.topic))
                other = secondary(lead, answer.agent)
                if other and other.topic not in _consumed(db, answer.id):
                    keys.update(providers_for(other.topic))
                for pending in source_requests(db, lead, answer, (), now):
                    if not pending.receivedAt:
                        keys.update(providers_for(pending.topic))
        except (ValueError, ClaudeError, TypeError, RecursionError, KeyError, IndexError):
            continue
    return keys


def _timeline(watch, store, batch, feeds, now):
    if not watch or not store:
        return [], None, None, False, []
    topic, baseline = watch.topic, watch.fact
    providers = providers_for(topic)
    inputs = [f for f in feeds if f.key in providers]
    due = min((f.dueAt for f in inputs if f.dueAt), default=None)
    label = " / ".join(f.name for f in inputs) or None
    packet = snapshot(store, batch, topic, now)
    rows = {f.date: f for f in packet.facts if comparable(f, baseline)} if packet else {}
    revised = baseline.date in rows and rows[baseline.date].value != baseline.value
    if rows:
        rows.setdefault(baseline.date, baseline)
    return [rows[day] for day in sorted(rows)[-25:]], due, label, revised, packet.facts if packet else []


def _first_observation(db, call, now, watch):
    """The first stored scan after the baseline, including a flat reading. Never backfill from today's series."""
    if not watch:
        return None
    row = db.execute("""SELECT detected,checkpoint FROM radar_agent_change
                        WHERE report=? AND detected<=? ORDER BY detected LIMIT 1""", (call, now.isoformat())).fetchone()
    if not row:
        return None
    try:
        first = Checkpoint.model_validate_json(row[1])
        fact = first.fact
        delta = fact.value - watch.fact.value
        direction = "increase" if delta > 0 else "decrease" if delta < 0 else "unchanged"
        if (not comparable(fact, watch.fact) or first.direction != direction
                or not watch.fact.date < fact.date <= datetime.fromisoformat(row[0]).date()):
            return None
        return Observation(detectedAt=row[0], **first.model_dump())
    except (ValueError, TypeError, RecursionError):
        return None


def _changes(db, call, now):
    items = db.execute('''SELECT detected,checkpoint FROM radar_agent_change
                          WHERE report=? AND detected<=? ORDER BY detected DESC LIMIT 24''',
                       (call, now.isoformat()))
    return [Observation(detectedAt=stamp, **Checkpoint.model_validate_json(payload).model_dump())
            for stamp, payload in items]


_RANGE_ROWS = TypeAdapter(list[PublicFact])


def watch_range(db, answer, now, *, packet=None):
    """A new observation must never enter its own reference range, even after a restart."""
    trace = answer.agent
    if (saved := trace.frozen_range()) is not None:
        return saved
    item = trace.evidence[int(trace.watchRef[1:]) - 1]
    try:
        row = db.execute("SELECT registered,observations FROM radar_watch_range WHERE report=?",
                         (answer.id,)).fetchone()
        if row:
            stamp = datetime.fromisoformat(row[0])
            rows = _RANGE_ROWS.validate_json(row[1])
            if (not answer.createdAt <= stamp <= now or not rows or rows[0] != item.fact
                    or any(r.filed and r.filed > stamp.date() for r in rows)):
                return None
            span = WatchRange.from_facts(rows)
            return span.model_copy(update={"registeredAt": stamp}) if span else None
        # Older reports may not have captured history. Register prospectively only while the
        # exact original vintage remains the latest and there has never been an update.
        if (not packet or packet.demo or answer.createdAt > now or item.fact not in newest(packet)
                or db.execute("SELECT 1 FROM radar_agent_change WHERE report=?", (answer.id,)).fetchone()):
            return None
        rows = history(item.fact, packet.facts)
        span = WatchRange.from_facts(rows)
        if not span or any(r.filed and r.filed > now.date() for r in rows):
            return None
        db.execute("INSERT OR IGNORE INTO radar_watch_range VALUES(?,?,?)",
                   (answer.id, now.isoformat(), _RANGE_ROWS.dump_json(rows).decode()))
        return span.model_copy(update={"registeredAt": now})
    except (ValueError, TypeError, RecursionError, sqlite3.OperationalError):
        return None


def missions(db, now, *, store=None, feeds=()):
    from .research_public import FeedBatch

    batch = FeedBatch(store, db, now) if store else None
    result = []
    delay = timedelta(hours=policy(db).reviewHours)
    rows = _rows(db, now, current=False)
    recent = {row[1] for row in rows}
    if len(rows) == 100:
        # Long-running quarterly reviews must stay visible even after many short studies.
        rows.extend(row for row in reversed(_rows(db, now, current=True)) if row[1] not in recent)
    costs = _study_costs(db, {row[0] for row in rows}, now)
    recoveries = {r[0] for r in db.execute("""SELECT child.id FROM radar_agent_run child
        JOIN radar_agent_run initial ON child.parent=initial.id AND initial.event=child.event
        JOIN claude_research_call c ON initial.id=c.id
        WHERE initial.parent IS NULL AND c.state='claude_unavailable' AND c.actual_micros=0
        AND child.started<=?""", (now.isoformat(),))}
    for row in rows:
        key, call, parent, mode, started, detected, raw, _, reason, status, _, _, cost, child = row
        try:
            lead, answer, watch = _unpack(row)
            usage = AttemptUsage.load(row[11]) if not answer else None
            trace = answer.agent if answer else None
            point = Checkpoint.model_validate_json(raw) if raw else None
            requests = source_requests(db, lead, answer, feeds, now)
            pending = requests[0] if requests else None
            previous = _latest_attempt(db, call, now) if trace and not child else None
            cross = None
            if not trace:
                running = status == "running" and now - datetime.fromisoformat(started) <= timedelta(seconds=TIMEOUT+30)
                state = "running" if running else "failed"
            elif child:
                state = "resumed"
            elif reason not in (None, "expired") or not _eligible(lead, now):
                state = "ended"
            else:
                cross = _cross_status(db, lead, answer, store, batch, feeds, now)
                changed = _needs_review(point, trace) and (not previous or point.fact.date > previous[1])
                if cross and cross.receivedAt and not cross.consumed:
                    changed = True
                if pending and pending.receivedAt and pending.topic not in _consumed(db, call):
                    changed = True
                state = "changed" if changed else "waiting"
            if call not in recent and state == "ended":
                continue
            tracked = watch if state in ("waiting", "changed") else None
            timeline, due, name, revised, facts = _timeline(tracked, store, batch, feeds, now)
            linked = aligned_companions(companions(trace, tracked), tracked.fact,
                                        point.fact if point and point.fact.date <= now.date() else None,
                                        facts) if tracked else []
            result.append(Mission(
                companions=linked,
                watchRange=watch_range(db, answer, now) if trace else None,
                crossWatch=cross,
                gridSlots=_grid_slots(db, lead, now) if tracked else [],
                studyCost=costs[key],
                timeline=timeline, localSeries=compare(timeline[:-11:-1]),
                nextCheck=due, sourceName=name, sameDayRevision=revised,
                opportunity=trace.opportunity if trace else None,
                opportunityGap=trace.opportunityGap if trace else None,
                proposedBy=trace.proposedBy if trace else None, pursueEvent=trace.pursueEvent if trace else None,
                pursueTopic=trace.evidence[int(trace.pursueRef[1:])-1].topic if trace and trace.pursueRef else None,
                eventId=key, title=lead.title, startedAt=started, reportId=call, state=state,
                previousId=None if call in recoveries else parent, recoveryOf=parent if call in recoveries else None,
                failureStage=_failure(status, usage) if state == "failed" else None,
                progress=_progress(db, call, now),
                mode=mode, detectedAt=detected, checkpoint=point, sourceRequest=pending, alsoWaiting=requests[1:],
                firstObservation=_first_observation(db, call, now, watch),
                changes=_changes(db, call, now) if point else [],
                reviewAfter=(previous[2] if previous else answer.createdAt) + delay if state == "changed" else None,
                failedThrough=previous[1] if previous and state in ("waiting", "changed") else None,
                model=answer.model if answer else usage.model if usage else None, estimatedUsd=cost / 1e6 if cost is not None else None,
                inputTokens=answer.inputTokens if answer else usage.inputs if usage else None,
                outputTokens=answer.outputTokens if answer else usage.outputs if usage else None,
                recoveredTopic=trace.recoveredTopic if trace else None,
                verdict=trace.verdict if trace else None, comparison=trace.comparison.text if trace else None,
                watch=watch.fact if watch else None, watchTopic=watch.topic if watch else None,
                trigger=trace.trigger if trace else None, turns=trace.turns if trace else None,
                tools=[step.tool for step in trace.steps] if trace else [],
            ))
        except (ValueError, ClaudeError, RecursionError, TypeError, KeyError):
            continue
    group_baselines(result)
    return result


def group_baselines(rows):
    groups = {}
    for row in rows:
        if row.state in ("waiting", "changed") and row.watch and row.watchTopic:
            groups.setdefault(observation_key(row.watchTopic, row.watch), []).append(row)
    for group in groups.values():
        if len({m.eventId for m in group}) >= 2:
            first = min(group, key=lambda m: (m.startedAt, m.reportId))
            for m in group:
                m.sharedBaselineId = first.reportId


def _needs_review(point, trace):
    if not point or point.direction == "unchanged":
        return False
    idea = trace.opportunity
    if not idea or not idea.confirmation or point.direction != idea.expected:
        return True
    # Intermediate improvement is recorded and visible, but cannot complete the selected test.
    return test_hit(idea.confirmation, idea.expected, trace.watchRange, point.fact.value) is True


def _checkpoint(watch, trigger, packet, now):
    if not packet:
        return None
    prior = watch.fact
    observed = next((f for f in newest(packet) if comparable(f, prior) and f.date > prior.date), None)
    if not observed:
        return None
    change = observed.value - prior.value
    direction = "increase" if change > 0 else "decrease" if change < 0 else "unchanged"
    return Checkpoint(fact=observed, direction=direction, matched=bool(change and trigger in ("change", direction)))


def _side_matches(lead, packet):
    if not packet:
        return False
    net = lead.packet.facts[6]
    sides = {f.label.split(" · ")[-1]: f.value for f in packet.facts
             if f.date == net.date and f.start == net.start and f.source == net.source}
    return ("杠杆资金多头变化" in sides and "杠杆资金空头变化" in sides
            and sides["杠杆资金多头变化"] - sides["杠杆资金空头变化"] == net.value)


def extend(store, db, batch, now, leads):
    """Resume a legacy report on a later observation or a newly verified same-release divergence."""
    candidates = {item.key(): item for item in leads if item.level == "priority" and item.packet}
    if not candidates:
        return None
    from .research_position_context import recovery
    for lead in candidates.values():
        if not _eligible(lead, now) or not (match := recovery(db, lead, now)):
            continue
        if (now - match[1] >= timedelta(hours=policy(db).reviewHours)
                and _side_matches(lead, snapshot(store, batch, "tff.13874A", now))):
            return lead, Continuation(report=match[0], created=match[1], recovery=True)
    for event, call, stamp, packet, raw, opened in db.execute("""
        SELECT e.id,c.id,c.started,c.packet,c.result,e.opened FROM radar_event e
        JOIN claude_research_call c ON e.call_id=c.id AND c.state='ok'
        WHERE e.closed IS NULL AND e.valid_until>? AND e.model_state IN ('ready','cached')
          AND NOT EXISTS(SELECT 1 FROM radar_agent_run a WHERE a.event=e.id)
        ORDER BY c.started
    """, (now.isoformat(),)):
        lead = candidates.get(event)
        if not lead or not _eligible(lead, now):
            continue
        try:
            saved, result, _ = read_saved((call, stamp, packet, raw))
            if (result.agent or saved.model_copy(update={"purpose": "radar"}) != lead.packet
                    or not result.createdAt <= now or lead.packet.evidence_issue(now)):
                continue
            latest = max(f.date for f in saved.facts)
            additions = collect(store, batch, lead.topic, now, lead.observedAt, lead=lead)
            if lead.topic == "capexCycle" and "MU.conversion" in additions:
                from .research_micron_timing import supplement
                if supplement(db, batch, lead, result.createdAt, now):
                    return lead, Continuation(report=call, created=result.createdAt, timing=True)
            for topic, other in additions.items():
                if topic in CONTEXT_TOPICS or topic in SIDE_TOPICS:
                    continue
                if max(f.date for f in other.facts) <= latest:
                    continue
                if topic == "chipTape":
                    from .research_chip_market import anchor
                    if max(f.date for f in other.facts) < anchor(datetime.fromisoformat(opened)):
                        continue
                if topic in ("funding", "sofrBand", "chipTape") or topic.startswith("pjm."):
                    provider = providers_for(topic)[0]
                    row = db.execute("SELECT fetched FROM radar_source WHERE source=?", (provider,)).fetchone()
                    fetched = datetime.fromisoformat(row[0]) if row and row[0] else None
                else:
                    fetched = batch.get(store, providers_for(topic)[0], now)[1].fetchedAt
                if fetched and result.createdAt < fetched <= now:
                    return lead, Continuation(report=call)
        except (ValueError, ClaudeError, TypeError, RecursionError):
            continue
    return None


def _record_change(db, event, call, previous_at, previous_json, check, now, span=None, idea=None):
    """Notify on direction changes, entry into a new extreme, or return to the frozen range."""
    prior = Checkpoint.model_validate_json(previous_json) if previous_json else None
    if prior and (check == prior or check.fact.date < prior.fact.date):
        return
    stamp, raw = now.isoformat(), check.model_dump_json()
    if prior and previous_at:
        db.execute("INSERT OR IGNORE INTO radar_agent_change VALUES(?,?,?)", (call, previous_at, previous_json))
    db.execute("INSERT OR IGNORE INTO radar_agent_change VALUES(?,?,?)", (call, stamp, raw))
    if not prior and check.direction == "unchanged":
        return
    crossed = (prior and idea and idea.confirmation
               and test_hit(idea.confirmation, idea.expected, span, prior.fact.value)
               != test_hit(idea.confirmation, idea.expected, span, check.fact.value))
    if (not prior or prior.direction != check.direction or crossed
            or span and span.locate(prior.fact.value) != span.locate(check.fact.value)):
        db.execute("UPDATE radar_agent_run SET detected=?,checkpoint=? WHERE id=?", (stamp, raw, call))
        db.execute("UPDATE radar_event SET updated=?,seen=NULL WHERE id=?", (stamp, event))


def _arrival(store, db, batch, lead, request, now):
    topic = request.topic
    if topic in ("pjmForecast", "pjmRegion", "pjmWindow"):
        ready = {}
        for name, verify in (("pjmForecast", recovered_forecast), ("pjmRegion", recovered_region)):
            if topic not in (name, "pjmWindow"):
                continue
            row = db.execute("SELECT fetched FROM radar_source WHERE source=?", (providers_for(name)[0],)).fetchone()
            fetched = datetime.fromisoformat(row[0]) if row and row[0] else None
            if fetched and request.requestedAt < fetched <= now and (packet := verify(db, lead, now)):
                ready[name] = packet
        if not ready:
            return None
        if len(ready) == 1:
            topic = next(iter(ready))
        elif not window_packet(ready["pjmForecast"], ready["pjmRegion"]):
            return None
    else:
        stamps = [batch.get(store, source, now)[1].fetchedAt for source in providers_for(topic)]
        if not any(t and request.requestedAt < t <= now for t in stamps) or not snapshot(store, batch, topic, now):
            return None
    return topic


def _consumed(db, report):
    """Failed reviews consume their own delivery only, never an independent later source."""
    used = {r[0] for r in db.execute("SELECT topic FROM radar_agent_delivery WHERE original=?", (report,))}
    # Legacy attempts had a date but no explicit source receipt.
    row = db.execute("""SELECT s.topic FROM radar_agent_supply s JOIN radar_agent_basis b ON b.original=s.report
                        JOIN radar_agent_run r ON r.id=b.report AND r.started>=s.received
                        WHERE s.report=? LIMIT 1""", (report,)).fetchone()
    if row:
        used.add(row[0])
    if "pjmWindow" in used:
        used.update(("pjmRegion", "pjmForecast"))
    return used


def _grid_review(db, lead, created, now):
    from .research_grid_demand import persistence_packet
    from .research_grid import HOUR, FRESH

    for topic, hours in GRID_REVIEWS.items():
        target = lead.observedAt + hours * HOUR
        if not target <= now <= target + FRESH:
            continue
        row = db.execute("SELECT fetched FROM radar_source WHERE source='grid'").fetchone()
        fetched = row and row[0] and datetime.fromisoformat(row[0])
        if not fetched or not target <= fetched <= now or fetched <= created:
            return None
        packet = persistence_packet(db, lead, now, after=created, offset=hours)
        if packet:
            return topic, packet
    return None


def _receive(store, db, batch, lead, answer, now):
    arrived = [topic for item in requests_for(lead, answer)
               if (topic := _arrival(store, db, batch, lead, item, now))]
    if (not arrived and lead.topic == "gridDemand" and not answer.agent.previousId
            and requested_topic(lead, answer.agent) in ("pjmWindow", "pjmForecast")):
        from .research_grid_demand import early_packet
        row = db.execute("SELECT fetched FROM radar_source WHERE source='grid'").fetchone()
        if (row and row[0] and answer.createdAt < datetime.fromisoformat(row[0]) <= now
                and early_packet(db, lead, now)):
            arrived.append("pjmEarly")
    used = _consumed(db, answer.id)
    arrived = [topic for topic in arrived if topic not in used]
    if not arrived and lead.topic == "MU" and "muCash" not in used and not answer.agent.previousId:
        from .research_micron_timing import cash_review
        watch = answer.agent.evidence[int(answer.agent.watchRef[1:]) - 1]
        if cash_review(db, batch, lead, answer.id, answer.createdAt, watch, now):
            arrived.append("muCash")
    if not arrived and lead.topic == "gridDemand":
        review = _grid_review(db, lead, answer.createdAt, now)
        if review and review[0] not in used:
            arrived.append(review[0])
    change = None
    if not arrived and (other := secondary(lead, answer.agent)) and other.topic not in used:
        if (change := _second_check(store, batch, answer, other, now)) and change.matched:
            arrived.append(other.topic)
    if not arrived:
        return None
    row = db.execute("SELECT topic FROM radar_agent_supply WHERE report=?", (answer.id,)).fetchone()
    topic = row[0] if row and row[0] in arrived else arrived[0]
    inserted = db.execute("""INSERT INTO radar_agent_supply VALUES(?,?,?)
        ON CONFLICT(report) DO UPDATE SET topic=excluded.topic, received=excluded.received
        WHERE excluded.topic!=radar_agent_supply.topic""",
                          (answer.id, topic, now.isoformat()))
    if inserted.rowcount:
        if change and change.matched:
            db.execute("INSERT INTO radar_agent_cross VALUES(?,?,?)",
                       (answer.id, now.isoformat(), change.model_dump_json()))
        db.execute("UPDATE radar_event SET updated=?,seen=NULL WHERE id=?", (now.isoformat(), lead.key()))
    return topic


def forecast_study(db, lead, now):
    """A sustained forecast surprise at the *same cutoff* can belong to an existing inquiry."""
    if lead.topic != "grid" or lead.level != "priority" or not lead.packet:
        return None
    rows = db.execute("""
        SELECT e.id,e.payload,c.id,c.started,c.packet,c.result,s.topic
        FROM radar_event e JOIN radar_agent_run r ON r.event=e.id
        JOIN radar_agent_supply s ON s.report=r.id
        JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
        WHERE e.observed=? AND e.family LIKE 'gridDemand/%' AND (e.closed IS NULL OR e.reason='expired')
        AND s.topic IN ('pjmForecast','pjmWindow') AND s.received<=?
        AND r.published IS NOT NULL AND c.state='ok' ORDER BY r.started DESC
    """, (lead.observedAt.isoformat(), now.isoformat()))
    for event, payload, call, started, packet, result, topic in rows:
        try:
            original = Lead.model_validate_json(payload)
            if (original.key() != event or original.topic != "gridDemand" or original.level != "priority"
                    or original.observedAt != lead.observedAt or not original.packet or original.packet.demo):
                continue
            _, saved, _ = read_saved((call, started, packet, result), original.packet)
            if saved.agent and requested_topic(original, saved.agent) in (topic, "pjmWindow"):
                return event
        except (ValueError, RecursionError, TypeError, ClaudeError):
            continue
    return None


def _prior_series(db, lead, answer, watch):
    """Walk published parents only. Failed attempts and same-date revisions add no observations."""
    rows = []
    for _ in range(8):
        trace = answer.agent
        if not trace:
            break
        item = trace.evidence[int(trace.watchRef[1:]) - 1]
        fact = item.fact
        if (item.topic != watch.topic or not comparable(fact, watch.fact) or fact.date > answer.createdAt.date()
                or (rows and (fact.date > rows[-1].date
                              or (fact.date == rows[-1].date and fact.value != rows[-1].value)))):
            break
        if not rows or rows[-1].date != fact.date:
            rows.append(PriorPoint(date=fact.date, value=fact.value, verdict=trace.verdict, trigger=trace.trigger))
        if not trace.previousId or len(rows) >= 4:
            break
        parent = db.execute("""
            SELECT c.id,c.started,c.packet,c.result FROM radar_agent_run r
            JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
            WHERE r.event=? AND r.id=? AND r.published IS NOT NULL AND r.published<=?
            AND r.started<? AND c.state='ok'
        """, (lead.key(), trace.previousId, answer.createdAt.isoformat(), answer.createdAt.isoformat())).fetchone()
        if not parent:
            break
        try:
            _, answer, _ = read_saved(parent, lead.packet)
        except (ClaudeError, ValueError, IndexError, RecursionError):
            break
    return tuple(rows)


def review(store, db, batch, now):
    selected = None
    delay = timedelta(hours=policy(db).reviewHours)
    for row in _rows(db, now, current=True):
        try:
            lead, result, watch = _unpack(row)
            if not _eligible(lead, now):
                continue
            trigger = result.agent.trigger
            packet = snapshot(store, batch, watch.topic, now)
            check = _checkpoint(watch, trigger, packet, now)
            supplied = _receive(store, db, batch, lead, result, now)
            if not packet or (check and row[6] and Checkpoint.model_validate_json(row[6]).fact.date > check.fact.date):
                continue
            span = watch_range(db, result, now, packet=packet if not check and not row[6] else None)
            if check:
                _record_change(db, lead.key(), result.id, row[5], row[6], check, now, span, result.agent.opportunity)
            previous = _latest_attempt(db, result.id, now)
            through = check.fact.date if check else watch.fact.date
            if previous and (through < previous[1] or (through == previous[1] and not supplied)):
                continue
            last = previous[2] if previous else result.createdAt
            if ((supplied or _needs_review(check, result.agent)) and selected is None
                    and now - last >= delay):
                pending = requested_topic(lead, result.agent)
                requests = requests_for(lead, result)
                if previous:
                    consumed = _consumed(db, result.id)
                    if pending in consumed:
                        pending = None
                    elif pending == "pjmWindow" and supplied != "pjmWindow":
                        if "pjmRegion" in consumed:
                            pending = "pjmForecast"
                        elif "pjmForecast" in consumed:
                            pending = "pjmRegion"
                    requests = tuple(item for item in requests if item.topic not in consumed)
                idea = result.agent.opportunity
                expected = idea.expected if idea else None
                first = _first_observation(db, result.id, now, watch)
                update = None
                if (first and check and first.fact.date <= check.fact.date and
                        (first.fact.date, first.fact.value) != (check.fact.date, check.fact.value)):
                    update = FirstUpdate(date=first.fact.date, value=first.fact.value)
                other = secondary(lead, result.agent)
                cross = other if other and other.topic == supplied else None
                selected = lead, Continuation(report=result.id, created=result.createdAt, watch=watch, trigger=trigger, recovered=supplied,
                                              cross=cross, cross_direction=result.agent.crossWatch.trigger if cross else None,
                                              requests=requests, first_update=update,
                                              through=through, pending=pending, expected=expected,
                                              confirmation=idea.confirmation if idea else None,
                                              original_range=span,
                                              peers=companions(result.agent, watch),
                                              series=_prior_series(db, lead, result, watch))
        except (ValueError, ClaudeError, TypeError, RecursionError):
            continue
    return selected


def publish(db, now):
    # A crash between the report commit and notification can only delay publication.
    rows = db.execute("""SELECT r.id,r.event FROM radar_agent_run r JOIN claude_research_call c ON r.id=c.id
                         WHERE r.published IS NULL AND c.state='ok'""").fetchall()
    for call, event in rows:
        db.execute("""UPDATE radar_event SET updated=?,seen=NULL,model_state='ready',call_id=?
                      WHERE id=? AND (closed IS NULL OR reason='expired')""", (now.isoformat(), call, event))
        db.execute("UPDATE radar_agent_run SET published=? WHERE id=?", (now.isoformat(), call))


def guard(token, now, lead, clock, prior=None, *, manual=False):
    key = lead.key()

    def reserve(db, cache_key, call_id):
        at = clock().astimezone(UTC)
        if not active(db, at, token) or at.date() != now.date():
            raise ClaudeError("claude_packet_changed")
        parent = prior.report if prior else None
        if not manual and not prior:
            model_guard(token, now, key, clock)(db, cache_key, call_id)
        else:
            row = db.execute("SELECT payload,call_id,reason FROM radar_event WHERE id=?", (key,)).fetchone()
            if (not row or Lead.model_validate_json(row[0]) != lead or row[2] not in (None, "expired")
                    or (prior and row[1] != prior.report) or not _eligible(lead, at)):
                raise ClaudeError("claude_packet_changed")
            if not manual:
                settings = policy(db)
                if prior and prior.recovery:
                    from .research_position_context import recovery
                    match = recovery(db, lead, at)
                    if not match or match[0] != prior.report:
                        raise ClaudeError("radar_attempted")
                    if at - match[1] < timedelta(hours=settings.reviewHours):
                        raise ClaudeError("claude_packet_changed")
                if prior and prior.watch and prior.through:
                    previous = _latest_attempt(db, prior.report, at)
                    if previous:
                        if prior.through < previous[1] or (prior.through == previous[1] and not prior.recovered):
                            raise ClaudeError("radar_attempted")
                        parent = previous[0]
                    attempt = (call_id, prior.report, prior.through.isoformat())
                    if prior.recovered:
                        row = db.execute("SELECT topic FROM radar_agent_supply WHERE report=? AND received<=?",
                                         (prior.report, at.isoformat())).fetchone()
                        if not row or row[0] != prior.recovered or prior.recovered in _consumed(db, prior.report):
                            raise ClaudeError("radar_attempted")
                        db.execute("INSERT INTO radar_agent_delivery VALUES(?,?,?,?)", (*attempt, prior.recovered))
                    else:
                        db.execute("INSERT INTO radar_agent_basis(report,original,as_of) VALUES(?,?,?)", attempt)
                if prior and prior.watch and settings.reviewHours:
                    last = db.execute("SELECT started FROM radar_agent_run WHERE id=?", (parent,)).fetchone()
                    if not last or at < datetime.fromisoformat(last[0]) + timedelta(hours=settings.reviewHours):
                        raise ClaudeError("claude_packet_changed")
                limit = settings.dailyCalls
                if limit is not None and count(db, at, "model") >= limit:
                    raise ClaudeError("radar_limit")
                if db.execute("SELECT 1 FROM claude_research_call WHERE cache_key=?", (cache_key,)).fetchone():
                    raise ClaudeError("radar_attempted")
                db.execute("INSERT INTO radar_debit(id,day,kind,source,cache_key) VALUES(?,?,'model',?,?)",
                           (call_id, now.date().isoformat(), key, cache_key))
        inserted = db.execute("""INSERT OR IGNORE INTO radar_agent_run(id,event,started,parent,mode)
                                VALUES(?,?,?,?,?)""", (call_id, key, now.isoformat(),
                                                      parent, "manual" if manual else "automatic"))
        if not inserted.rowcount:
            raise ClaudeError("radar_attempted")
    return reserve


def candidate_topics(db, now):
    """Require an unclaimed public alert and exclude already researched reporting periods."""
    known = {symbol: (tool, category) for tool, (symbol, category) in PROPOSALS.items()}
    placeholders = ",".join("?" for _ in known)
    rows = db.execute(f"""
        SELECT id,payload FROM radar_event
        WHERE family IN ({placeholders}) AND closed IS NULL AND valid_until>?
          AND opened<=? AND call_id IS NULL AND model_state IN ('local','pending','quota','budget','disabled','offline')
          AND NOT EXISTS(SELECT 1 FROM radar_agent_run a WHERE a.event=radar_event.id)
          AND NOT EXISTS(SELECT 1 FROM radar_debit d WHERE d.kind='model' AND d.source=radar_event.id)
    """, (*known, now.isoformat(), now.isoformat()))
    found = {}
    for key, raw in rows:
        try:
            lead = Lead.model_validate_json(raw)
            if (lead.level != "watch" or lead.family != lead.topic or lead.topic not in known
                    or lead.category != known[lead.topic][1]
                    or not lead.packet or lead.packet.demo or not lead.observedAt <= now < lead.expiresAt
                    or lead.key() != key or lead.packet.evidence_issue(now)):
                continue
            if lead.category in ("rates", "earnings"):
                if not lead.packet.facts:
                    continue
                end = max(f.date for f in lead.packet.facts).isoformat()
                if db.execute("""SELECT 1 FROM radar_event earlier
                                 JOIN radar_agent_run r ON r.event=earlier.id
                                 WHERE earlier.family=? AND json_valid(earlier.payload)
                                 AND (SELECT max(json_extract(value,'$.date'))
                                      FROM json_each(earlier.payload, '$.packet.facts'))=? LIMIT 1""",
                              (lead.family, end)).fetchone():
                    continue
            found[known[lead.topic][0]] = lead
        except (ValueError, RecursionError):
            continue
    return found


def sector_candidate(db, now, leads):
    """Promote the existing monthly alert only once, even across data revisions."""
    from .research_flow_split import context
    if not any(lead.topic == "flows" and lead.level == "watch" for lead in leads):
        return None
    lead = candidate_topics(db, now).get("flows")
    if (not lead or lead not in leads or family_wait(db, lead.family, now, policy(db).reviewHours)
            or not context(db, lead, now)):
        return None
    if db.execute("""SELECT 1 FROM radar_event e JOIN radar_debit d ON d.source=e.id
                     WHERE d.kind='model' AND e.family='flows' AND e.observed=?""",
                  (lead.observedAt.isoformat(),)).fetchone():
        return None
    return lead


def debt_candidate(store, batch, now, leads):
    """One study per ETF report quarter, even if Z.1 is revised and refiled."""
    from .research_etf import debt_mix
    if not any(lead.topic == "etf" and lead.level == "watch" for lead in leads):
        return None
    db = batch.db
    lead = candidate_topics(db, now).get("etf")
    if not lead or lead not in leads or family_wait(db, lead.family, now, policy(db).reviewHours):
        return None
    source = snapshot(store, batch, "etf", now)
    if not source or source.facts != lead.packet.facts:
        return None
    mix = debt_mix(source.facts)
    if not mix or not mix.reversal:
        return None
    if db.execute("""SELECT 1 FROM radar_event e JOIN radar_agent_run r ON r.event=e.id
                     WHERE e.family='etf' AND CASE WHEN json_valid(e.payload)
                         THEN json_extract(e.payload, '$.packet.facts[0].date')=? ELSE 1 END LIMIT 1""",
                  (mix.current.isoformat(),)).fetchone():
        return None
    return lead


def proposal(db, now, leads):
    targets = {item.key(): item for item in candidate_topics(db, now).values() if item in leads}
    if not targets:
        return None
    for row in _rows(db, now, current=True):
        try:
            original, result, _ = _unpack(row)
            trace = result.agent
            target = targets.get(trace.pursueEvent)
            if not target or not _eligible(original, now) or trace.proposedBy:
                continue
            fact = trace.evidence[int(trace.pursueRef[1:]) - 1]
            if not proposal_fact(fact.topic, fact.fact, target):
                continue
            if family_wait(db, target.family, now, policy(db).reviewHours):
                continue
            return target, (result.id, "E" + str(1 + target.packet.facts.index(fact.fact)))
        except (ClaudeError, ValueError, RecursionError, IndexError, TypeError):
            continue
    return None


def prepare(store, batch, token, clock, lead, now, prior=None, origin=None):
    catalog = collect(store, batch, lead.topic, now, lead.observedAt, lead=lead)
    if lead.topic == "inflation" and "realRates" not in catalog:
        return None
    if lead.topic == "ticDivergence" and "ticResidual" not in catalog:
        return None
    if lead.topic == "flows" and catalog and not prior and not origin:
        from .research_flow_split import context
        if sector := context(batch.db, lead, now):
            catalog["ticSectors"] = sector
        elif lead.level == "watch":
            return None
    if not catalog or (prior and prior.watch and prior.watch.topic not in catalog):
        return None
    if prior and prior.cross and prior.cross.topic not in catalog:
        return None
    if prior and prior.recovery:
        from .research_position_context import recovery
        match = recovery(batch.db, lead, now)
        if not match or match[0] != prior.report or not _side_matches(lead, catalog.get("tff.13874A")):
            return None
        catalog["positionBackdrop"] = match[2]
    cash_column = None
    if prior and prior.recovered == "muCash":
        from .research_micron_timing import cash_review
        detail = cash_review(batch.db, batch, lead, prior.report, prior.created, prior.watch, now)
        if not detail:
            return None
        catalog["muCash"], cash_column = detail
    if prior and prior.timing:
        from .research_micron_timing import supplement
        timing = supplement(batch.db, batch, lead, prior.created, now)
        if not timing or "MU.conversion" not in catalog:
            return None
        catalog["muQuarter"] = timing
    if prior and prior.recovered == "pjmEarly" and "pjmEarly" not in catalog:
        return None
    if not prior or prior.recovered != "pjmEarly":
        catalog.pop("pjmEarly", None)
    if prior and prior.recovered in GRID_REVIEWS:
        review = prior.created and _grid_review(batch.db, lead, prior.created, now)
        if not review or review[0] != prior.recovered:
            return None
        catalog.pop("pjmPersistence", None)
        catalog[review[0]] = review[1]
    if prior and prior.recovered == "pjmWindow":
        if not {"pjmForecast", "pjmRegion"} <= catalog.keys():
            return None
        merged = window_packet(catalog.pop("pjmForecast"), catalog.pop("pjmRegion"))
        if not merged:
            return None
        catalog["pjmWindow"] = merged
    docs = [doc for doc in web.options(lead.packet, catalog, now) if web.available(batch.db, now, doc)]
    missing = set() if lead.linkedResearch or lead.policyFunding else set(choices(lead.topic)) - set(catalog)
    candidates = {} if origin else {k: v for k, v in candidate_topics(batch.db, now).items() if k in catalog}
    shape = None
    if lead.topic == "gridDemand" and "pjmPeers" in catalog and not (prior and prior.recovered in GRID_REVIEWS):
        from .research_grid_sensitivity import read
        opened = batch.db.execute("SELECT opened FROM radar_event WHERE id=?", (lead.key(),)).fetchone()
        if opened and (study := read(batch.db, lead, datetime.fromisoformat(opened[0]), now)):
            shape = study.shape
    related = []
    if lead.topic == "weekReview":
        from .research_weekly import watch_context
        related = watch_context(batch.db, lead, catalog, now)
        if related is None or not lead.weeklyReports:
            return None
    historical = None
    # Leave room for the required primary and cross-source citations in constrained sessions.
    if (lead.topic in ("weekReview", "chipDivergence", "rateTransmission", "flows", "policySplit", "nuclearSupply")
            and {"realRates", "curve"} & catalog.keys()
            and not {"rateBridge", "policyBridge", "ticSectors"} & catalog.keys()
            and not prior and not origin):
        from .research_rate_history import study
        historical = study(batch, now)
    from .research_transmission import investigation
    return Investigation(store, token, clock, lead.packet, catalog, prior=prior, documents=docs, missing=missing,
                         transmission=investigation(lead, catalog),
                         historical=historical, related=related, shape=shape, cash_column=cash_column,
                         candidates=candidates, origin=origin,
                         tracked=tracked_observations(batch.db, now, lead.key()))


def run(store, config, token, clock, lead, now, reads, investigation, *, manual=False):
    reserve = guard(token, now, lead, clock, investigation.prior, manual=manual)

    def on_reserve(db, key, call_id):
        if ("ticSectors" in investigation.catalog and lead.level == "watch" and not manual
                and sector_candidate(db, clock().astimezone(UTC), [lead]) != lead):
            raise ClaudeError("claude_packet_changed")
        if investigation.origin and proposal(db, clock().astimezone(UTC), [lead]) != (lead, investigation.origin):
            raise ClaudeError("claude_packet_changed")
        reserve(db, key, call_id)
        investigation.progress = lambda *args: _log(store, call_id, clock, *args)

    result = analyze(store, config, lead.packet, now, reads=reads, investigation=investigation, on_reserve=on_reserve)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        publish(db, max(clock().astimezone(UTC), now + timedelta(microseconds=1)))
    return result
