"""Bounded proactive research. This worker has no access to a portfolio or notification credentials."""
import asyncio
from datetime import UTC, datetime, timedelta
import logging

from starlette.concurrency import run_in_threadpool

from . import research_agent_queue as agent
from .research_claude import (TIMEOUT, ClaudeConfig, ClaudeError, analyze, cached_result, gateway_reachable)
from .research_public import FeedReads
from .research_flow_split import capture as capture_flows
from .research_micron_timing import capture as capture_timing
from .research_radar_balance import capture as capture_balances, capture_growth
from .research_radar_desktop import deliver
from .research_radar_feeds import read_document, refresh_one
from .research_radar_followup import record_followups
from .research_radar_signals import Lead, electricity, screen
from .research_radar_store import acquire, active, count, family_wait, model_guard, policy, release

LOG = logging.getLogger(__name__)


def _close(db, event_id, now, reason):
    db.execute("""UPDATE radar_event SET closed=?,updated=?,reason=?,seen=NULL
                  WHERE id=? AND closed IS NULL""", (now, now, reason, event_id))


def _merge(db, leads, endings, now):
    stamp = now.isoformat()
    current = {lead.family: lead for lead in leads}
    retained = {}
    opened = db.execute("SELECT id,family,payload,valid_until FROM radar_event WHERE closed IS NULL").fetchall()
    for event_id, family, raw, until in opened:
        try:
            old = Lead.model_validate_json(raw)
            if old.family != family or old.key() != event_id:
                raise ValueError("invalid_lead")
        except (ValueError, RecursionError):
            # Preserve the original evidence for repair. Never use it to extend,
            # suppress or authorize analysis of another observation.
            db.execute("UPDATE radar_event SET closed=?,reason='invalid' WHERE id=?", (stamp, event_id))
            continue
        if family in endings:
            _close(db, event_id, stamp, endings[family])
            continue
        if until <= stamp:
            _close(db, event_id, stamp, "expired")
            continue
        lead = current.get(family)
        if not lead or lead.key() == event_id:
            continue
        if lead.observedAt < old.observedAt:
            current.pop(family)
        elif lead.topic in ("issuerRelease", "policyNotice") and lead.observedAt == old.observedAt:
            # The subscription can later drop a member or revise its headline.
            # Keep the first known set of documents and the original detection clock.
            current.pop(family)
        elif family == "inflation" and lead.observedAt == old.observedAt:
            # A revision is not a new month and must never trigger a second initial study.
            current.pop(family)
            from .research_macro_turn import _values
            first = _values(old.packet)
            current_month = _values(lead.packet)
            if not first or not current_month or current_month[1] * first[1] < 0:
                _close(db, event_id, stamp, "revised")
        elif family in ("grid", "funding", "sofrTail", "regional") and old.level == lead.level and old.direction == lead.direction:
            # Keep the first published evidence immutable. A rolling observation extends
            # the episode, without a new notification, model call or rewritten citation.
            db.execute("UPDATE radar_event SET valid_until=? WHERE id=?", (lead.expiresAt.isoformat(), event_id))
            current.pop(family)
            # A delayed initial study must still match the open event and cite its first
            # observation. Never pay for a frozen reading after its own freshness window.
            if old.observedAt < lead.observedAt and old.expiresAt > now:
                retained[family] = old
        else:
            escalated = old.level == "watch" and lead.level == "priority" and old.direction == lead.direction
            reason = "escalated" if escalated else "superseded"
            _close(db, event_id, stamp, reason)
    for lead in current.values():
        state = "pending" if lead.level == "priority" and lead.packet else "local"
        db.execute("""INSERT OR IGNORE INTO radar_event
            (id,family,observed,opened,payload,updated,valid_until,model_state) VALUES(?,?,?,?,?,?,?,?)""",
                   (lead.key(), lead.family, lead.observedAt.isoformat(), stamp, lead.model_dump_json(), stamp,
                    lead.expiresAt.isoformat(), state))
    return [*current.values(), *retained.values()]


def _interval_history(db, now):
    doc = read_document(db, "grid", now)
    if not doc or not doc.grid:
        return
    stamp = now.isoformat()
    for signal in doc.intervalSignals:
        if not now - timedelta(hours=18) < signal.through < doc.grid.through <= now:
            continue
        lead = electricity(signal)
        if not lead:
            continue
        # Ended inside the sampling gap. Archive as unread history without making
        # the event eligible for the live queue, a desktop alert or a model debit.
        db.execute("""INSERT OR IGNORE INTO radar_event
            (id,family,observed,opened,payload,updated,valid_until,model_state,closed,reason)
            VALUES(?,?,?,?,?,?,?,'local',?,'interval')""",
            (lead.key(), lead.family, lead.observedAt.isoformat(), stamp, lead.model_dump_json(),
             stamp, lead.expiresAt.isoformat(), stamp))


def _reconcile(db, now):
    rows = db.execute("""SELECT e.id,c.state,c.started FROM radar_event e
        LEFT JOIN claude_research_call c ON e.call_id=c.id WHERE e.model_state='running'""").fetchall()
    for event_id, state, started in rows:
        if state == "running" and started > (now - timedelta(seconds=TIMEOUT + 30)).isoformat():
            continue
        label = "ready" if state == "ok" else "failed"
        db.execute("UPDATE radar_event SET model_state=?,updated=?,seen=NULL WHERE id=?",
                   (label, now.isoformat(), event_id))


def _select(db, leads, now, config, *, agent_enabled):
    settings = policy(db)
    limit = settings.dailyCalls
    available = limit is None or count(db, now, "model") < limit
    selected = None
    reused = False
    for lead in sorted(leads, key=lambda l: (l.category == "grid", not bool(l.linkedResearch or l.weeklyReports or l.policyFunding),
                                             -l.observedAt.timestamp(), l.family)):
        if lead.level != "priority" or not lead.packet or lead.packet.evidence_issue(now):
            continue
        key = lead.key()
        row = db.execute("""SELECT model_state,updated FROM radar_event
                            WHERE id=? AND closed IS NULL AND call_id IS NULL""", (key,)).fetchone()
        if not row or row[0] in ("failed", "invalid"):
            continue
        packet = lead.packet
        # A generic rates brief lacks the two linked studies and their tool evidence.
        variants = () if lead.weeklyReports or lead.linkedResearch or lead.policyFunding or lead.topic == "inflation" else (packet, packet.model_copy(update={"purpose": None}))
        for variant in variants:
            try:
                saved = cached_result(db, config.cache_key(variant), variant)
            except ClaudeError:
                db.execute("UPDATE radar_event SET model_state='invalid' WHERE id=?", (key,))
                break
            if saved and saved.createdAt <= now:
                db.execute("""UPDATE radar_event SET call_id=?,model_state='cached',seen=NULL,updated=?
                              WHERE id=?""", (saved.id, now.isoformat(), key))
                reused = True
                break
        else:
            if row[0] == "linked" or (agent_enabled and agent.forecast_study(db, lead, now)):
                status = "linked"
            elif config.profile != "local_gateway" or not config.enabled or not config.configured or not config.executable:
                status = "disabled"
            elif limit == 0:
                status = "local"
            elif not available:
                status = "quota"
            elif family_wait(db, lead.family, now, settings.reviewHours):
                status = "cooldown"
            elif selected:
                status = "pending"
            else:
                selected = lead
                status = "pending"
            if status != row[0]:
                db.execute("UPDATE radar_event SET model_state=? WHERE id=?", (status, key))
    return selected, reused


def _report(store, token, now, config, clock, *, aihot_enabled=False):
    agent_enabled = agent.enabled(config)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not active(db, now, token):
            return None
        _reconcile(db, now)
        agent.publish(db, now)
        from .research_radar_weather import retain
        stations = read_document(db, "weather", now)
        retain(db, stations.temperatures if stations else [], now)
        leads, endings, batch = screen(store, db, now, aihot_enabled=aihot_enabled)
        if agent_enabled:
            from .research_policy_split import signal as policy_signal
            if policy_lead := policy_signal(batch, now):
                leads.append(policy_lead)
            from .research_rate_transmission import signal
            if combined := signal(store, batch, now):
                leads.append(combined)
            from .research_weekly import signal as weekly_signal
            if weekly := weekly_signal(batch, now):
                leads.append(weekly)
        eligible = _merge(db, leads, endings, now)
        _interval_history(db, now)
        capture_flows(db, batch, eligible, now)
        capture_balances(db, batch, now, leads)
        capture_growth(db, batch, now, leads)
        capture_timing(db, batch, now, leads)
        record_followups(db, batch, now)
        # Record arrivals first so a newly published forecast doesn't launch two paid studies.
        pending = agent.review(store, db, batch, now) if agent_enabled else None
        if any(l.topic == "inflation" for l in eligible):
            from .research_agent import snapshot
            # A pending cross-check must not block independent studies if its rate series is missing.
            if not agent_enabled or not snapshot(store, batch, "realRates", now):
                for item in eligible:
                    if item.topic == "inflation":
                        db.execute("UPDATE radar_event SET model_state='local' WHERE id=? AND model_state='pending'",
                                   (item.key(),))
                eligible = [l for l in eligible if l.topic != "inflation"]
        chosen, reused = _select(db, eligible, now, config, agent_enabled=agent_enabled)
        prior = investigation = origin = None
        if agent_enabled:
            cap = policy(db).dailyCalls
            if (not chosen and config.enabled and config.profile == "local_gateway"
                    and config.configured and config.executable and (cap is None or count(db, now, "model") < cap)):
                pending = pending or agent.extend(store, db, batch, now, leads)
                if pending:
                    chosen, prior = pending
                elif suggested := agent.proposal(db, now, leads):
                    chosen, origin = suggested
                else:
                    chosen = (agent.sector_candidate(db, now, eligible)
                              or agent.debt_candidate(store, batch, now, eligible))
            if chosen:
                investigation = agent.prepare(store, batch, token, clock, chosen, now, prior, origin)
        if not chosen or ((prior or origin or chosen.linkedResearch or chosen.policyFunding
                           or chosen.level == "watch" or chosen.topic in ("weekReview", "nuclearSupply", "ticDivergence", "inflation")) and not investigation):
            return "cached" if reused else None
        reads = FeedReads(now)
        # Guard against a concurrent interactive refresh of any contributing feed.
        if chosen.category != "grid" or investigation:
            reads.rows = {key: row for key, (row, _) in batch.feeds.items()}
    key = chosen.key()
    try:
        if investigation:
            result = agent.run(store, config, token, clock, chosen, now, reads, investigation)
        else:
            result = analyze(store, config, chosen.packet, now, reads=reads,
                             on_reserve=model_guard(token, now, key, clock))
        state, call = ("cached" if result.cached else "ready"), result.id
    except ClaudeError as exc:
        state, call = {
            "claude_busy": "pending", "claude_packet_changed": "pending", "claude_disabled": "disabled",
            "claude_daily_limit": "budget", "claude_monthly_limit": "budget", "radar_limit": "quota",
            "claude_archive_invalid": "invalid", "claude_ineligible": "invalid",
        }.get(str(exc), "failed"), None
        if exc.stage == "offline":
            state = "offline"
    if prior or (investigation and state == "ready"):
        # agent.run publishes a fresh result and its notification in one transaction.
        # A second stamp here could hide it or undo an acknowledgement made in between.
        # A failed continuation must not erase a previously published report.
        return state
    # Use completion time for acknowledgements, even when an injected clock is frozen.
    completed = max(clock().astimezone(UTC), now + timedelta(microseconds=1))
    with store.connect() as db:
        db.execute("""UPDATE radar_event SET call_id=coalesce(?,call_id),model_state=?,
                      updated=CASE WHEN ? IS NULL THEN updated ELSE ? END,
                      seen=CASE WHEN ? IS NULL THEN seen ELSE NULL END WHERE id=?""",
                   (call, state, call, completed.isoformat(), call, key))
    return state


def tick(store, clock, *, config=None, transport=None, aihot_enabled=False):
    now = clock().astimezone(UTC)
    current_config = config or ClaudeConfig.from_settings({})
    token = acquire(store, now)
    if not token:
        return None
    error = source = state = reachable = None
    try:
        try:
            source = refresh_one(store, now, token, clock=clock, transport=transport, config=current_config,
                                 aihot_enabled=aihot_enabled)
        except Exception:
            # A provider failure must not suppress alerts from independent public data.
            error = "refresh"
            LOG.warning("Radar source refresh failed")
        state = _report(store, token, clock().astimezone(UTC), current_config, clock, aihot_enabled=aihot_enabled)
        reachable = gateway_reachable(current_config)
        try:
            deliver(store, token, clock().astimezone(UTC))
        except Exception:
            error = error or "desktop"
            LOG.warning("Local notification unavailable")
        return state
    except Exception:
        error = "screen"
        raise
    finally:
        release(store, clock().astimezone(UTC), token, error, started=now, source=source, model=state,
                reachable=reachable)


def _iteration(store, clock, settings):
    if settings.get("RICHMAN_RADAR_ENABLED") != "1":
        return 60
    tick(store, clock, config=ClaudeConfig.from_settings(settings), aihot_enabled=settings.get("aihotEnabled") == "1")
    # A competing process or an early timer wake can leave a short wait on the
    # same lease. Sleeping another fixed minute would miss a whole scan.
    with store.connect() as db:
        row = db.execute("SELECT next_scan,paused,lease_until FROM radar_control WHERE id=1").fetchone()
    if not row or not row[0] or row[1] or row[2]:
        return 60
    seconds = (datetime.fromisoformat(row[0]) - clock().astimezone(UTC)).total_seconds()
    return min(61, max(1, seconds + .25))


async def run_radar(store, clock, integrations, archive):
    def collect():
        with archive.collecting():
            return _iteration(store, clock, integrations.values)

    while integrations.values.get("RICHMAN_RADAR_ENABLED") == "1":
        delay = 60
        worker = asyncio.create_task(run_in_threadpool(collect))
        try:
            delay = await asyncio.shield(worker)
        except asyncio.CancelledError:
            await asyncio.gather(worker, return_exceptions=True)
            raise
        except Exception:
            LOG.warning("Proactive public research iteration failed")
        await asyncio.sleep(delay)
