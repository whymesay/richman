"""Read-only worker health. Project the next eligible request, never dispatch it."""
from datetime import timedelta
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel

from .models import UtcDatetime
from .research_agent_models import MAX_AGENT_STEPS
from .research_radar_feeds import NAMES as FEED_NAMES, candidate, request_plan
from .research_uprates import SOURCE_KEY

NAMES = {**FEED_NAMES, SOURCE_KEY: "EIA · 核电计划增容原文"}


def scan_version(db, now):
    """A cheap local cursor. Never read prompt, report or tool input bodies."""
    row = db.execute("""SELECT revision,completed,lease_until,next_scan,error
                        FROM radar_control WHERE id=1""").fetchone()
    active = bool(row and row[2] and row[2] > now.isoformat())
    # Only the scheduler writes automatic progress. A finished lease changes
    # completed even when no research was dispatched.
    latest = steps = None
    if active:
        latest = db.execute("""SELECT r.id,r.published,c.state FROM radar_agent_run r
                            LEFT JOIN claude_research_call c ON c.id=r.id
                            ORDER BY r.started DESC,r.rowid DESC LIMIT 1""").fetchone()
        if latest:
            steps = db.execute("""SELECT position,stamp,outcome,amount FROM radar_agent_log
                                WHERE report=? AND position BETWEEN 1 AND ? ORDER BY position""",
                               (latest[0], MAX_AGENT_STEPS)).fetchall()
    return sha256(repr((row, active, latest, steps)).encode()).hexdigest()[:32]


class Pulse(BaseModel):
    state: Literal["starting", "running", "monitoring", "late", "issue"]
    lastScan: UtcDatetime | None
    gatewayReachable: bool | None
    gatewaySince: UtcDatetime | None
    sharedEstimatedUsd: float
    sharedUnpriced: int
    sharedCalls: int


def pulse(db, now):
    """Read the scheduler's last probe. Browser polling never probes a port or starts Claude."""
    row = db.execute("SELECT completed,lease_until,next_scan,error FROM radar_control WHERE id=1").fetchone()
    last, lease, due, issue = row or (None, None, None, None)
    cutoff = (now - timedelta(minutes=2)).isoformat()
    if lease and lease > now.isoformat():
        state = "running"
    elif (lease and lease <= now.isoformat()) or (due and due < cutoff):
        state = "late"
    elif issue:
        state = "issue"
    else:
        state = "monitoring" if last else "starting"
    gateway = db.execute("""SELECT reachable,since FROM radar_gateway_state
                            WHERE observed=? AND observed BETWEEN ? AND ?""",
                         (last, (now-timedelta(minutes=5)).isoformat(), now.isoformat())).fetchone()
    calls, missing, cost = db.execute("""
        SELECT count(*),count(*)-count(actual_micros),coalesce(sum(actual_micros),0)
        FROM claude_research_call WHERE started BETWEEN ? AND ?
    """, (now.date().isoformat(), now.isoformat())).fetchone()
    return Pulse(state=state, lastScan=last, gatewayReachable=bool(gateway[0]) if gateway else None,
                 gatewaySince=gateway[1] if gateway else None, sharedEstimatedUsd=cost / 1e6,
                 sharedUnpriced=missing, sharedCalls=calls)


class ScanRow(BaseModel):
    completed: UtcDatetime
    source: str | None
    outcome: str | None
    model: str | None
    issue: str | None


class Activity(BaseModel):
    scans: int
    since: UtcDatetime | None
    lastHour: int
    issues: int
    recent: list[ScanRow]
    nextReason: Literal["paused", "running", "cache", "limit", "ready", "waiting", "tomorrow"]
    nextSource: str | None
    eligibleAt: UtcDatetime | None


def forecast(db, now, remaining, feeds, policy, running, *, config=None):
    if policy.paused:
        return "paused", None, None
    if running:
        return "running", None, None
    if not policy.dailyRequests:
        return "cache", None, None
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if remaining <= 0:
        return "limit", None, tomorrow
    # Only eligibility can change at a source deadline or a budget release.
    # Stop at UTC rollover instead of assuming a new daily or monthly allowance.
    at = now
    times = {s.dueAt for s in feeds if s.dueAt and now < s.dueAt < tomorrow}
    while at < tomorrow:
        if key := candidate(db, at, remaining, feeds, config=config):
            return ("ready" if at == now else "waiting"), NAMES[key], at
        slot = request_plan(db, at, remaining, feeds).nextRelease
        if slot and at < slot < tomorrow:
            times.add(slot)
        at = min((t for t in times if t > at), default=tomorrow)
    return "tomorrow", None, tomorrow


def activity(db, now, remaining, feeds, policy, running, *, config=None):
    after = (now - timedelta(days=1)).isoformat()
    hour = (now - timedelta(hours=1)).isoformat()
    count, first, recent, issues = db.execute("""
        SELECT count(*),min(completed),count(*) FILTER (WHERE completed>?),
               count(*) FILTER (WHERE issue IS NOT NULL OR outcome IN ('failed','regressed','limited')
                                OR model IN ('failed','invalid'))
        FROM radar_scan WHERE completed>? AND completed<=?
    """, (hour, after, now.isoformat())).fetchone()
    rows = db.execute("""
        SELECT completed,source,outcome,model,issue FROM radar_scan
        WHERE completed>? AND completed<=? AND (source IS NOT NULL OR model IS NOT NULL OR issue IS NOT NULL)
        ORDER BY completed DESC LIMIT 6
    """, (after, now.isoformat()))
    summaries = [ScanRow(completed=t, source=NAMES.get(key), outcome=outcome, model=model, issue=issue)
                 for t, key, outcome, model, issue in rows]
    reason, source, at = forecast(db, now, remaining, feeds, policy, running, config=config)
    return Activity(scans=count, since=first, lastHour=recent, issues=issues, recent=summaries,
                    nextReason=reason, nextSource=source, eligibleAt=at)
