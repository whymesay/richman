"""On-demand local audit of public traffic and actual CLI results, excluding all prompt contents."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Literal, NamedTuple

from pydantic import BaseModel

from .research_claude import TIMEOUT, AttemptUsage, ClaudeError, Focus, read_saved


class Totals(BaseModel):
    calls: int
    successes: int
    unpriced: int
    inputTokens: int | None
    outputTokens: int | None
    incompleteTokens: int
    reservedUsd: float
    estimatedUsd: float
    overLimit: int


class ModelUsage(Totals):
    model: str | None


Outcome = Literal["saved", "expired", "pending", "timeout", "invalid", "citations", "login",
                  "limit", "unavailable", "unreadable", "other"]
_OUTCOMES = {
    "company_ok": "saved", "expired": "expired", "claude_timeout": "timeout", "claude_invalid_response": "invalid",
    "claude_invalid_citations": "citations", "claude_login_required": "login",
    "claude_call_limit": "limit", "claude_unavailable": "unavailable",
}


class TopicUsage(Totals):
    focus: Focus | None
    outcome: Outcome
    cacheReadTokens: int | None
    cacheWriteTokens: int | None
    incompleteCache: int


class DownloadUsage(BaseModel):
    source: str
    requests: int
    bytesRead: int


class UsageDetail(BaseModel):
    month: str
    models: list[ModelUsage]
    topics: list[TopicUsage]
    sources: list[DownloadUsage]


def _source(key: str) -> str:
    if key == "fed:webfetch":
        return "fomc"
    if key in ("tips:webfetch", "treasury:webfetch", "micron_ir:webfetch", "microsoft_ir:webfetch", "nvidia_ir:webfetch"):
        return key.removesuffix(":webfetch")
    if key == "cftc:webfetch":
        return "cftc"
    if key in ("funding", "funding:webfetch"):
        return "funding"
    if key in ("grid", "dom", "grid:webfetch"):
        return "eia930"
    if key in ("fed", "cloud", "nvda", "azure", "eia"):
        return "aihot"
    if key.startswith("sec:"):
        return "sec"
    return key if key in {"etf", "treasury", "h41", "tips", "fomc", "fred", "tic", "cftc", "apple_ir",
                          "nvidia_ir", "micron_ir", "microsoft_ir"} else "other"


class _Call(NamedTuple):
    success: bool
    reserved: int
    charged: int | None
    inputs: int | None
    outputs: int | None
    read: int | None
    write: int | None


def _reported(counts: Iterable[int | None]) -> int | None:
    values = [n for n in counts if n is not None]
    return sum(values) if values else None


def _totals(rows: list[_Call]) -> dict:
    return dict(
        calls=len(rows), successes=sum(r.success for r in rows), unpriced=sum(r.charged is None for r in rows),
        inputTokens=_reported(r.inputs for r in rows), outputTokens=_reported(r.outputs for r in rows),
        incompleteTokens=sum(r.inputs is None or r.outputs is None for r in rows),
        reservedUsd=sum(max(r.reserved, r.charged or 0) for r in rows) / 1e6,
        estimatedUsd=sum(r.charged or 0 for r in rows) / 1e6, overLimit=sum(0 < r.reserved < (r.charged or 0) for r in rows),
    )


def _calls(db, bounds, now):
    rows = db.execute("""
        SELECT state,reserved_micros,actual_micros,id,started,packet,result
        FROM claude_research_call WHERE started>=? AND started<? ORDER BY started DESC
    """, bounds)
    cutoff = (now.astimezone(UTC) - timedelta(seconds=TIMEOUT + 30)).isoformat()
    for state, reserved, charged, *record in rows:
        model = inputs = outputs = focus = read = write = None
        outcome = _OUTCOMES.get(state, "other")
        if state == "running":
            outcome = "pending" if record[1] >= cutoff else "expired"
        if state == "ok":
            try:
                packet, result, receipt = read_saved(record)
            except ClaudeError:
                outcome = "unreadable"
            else:
                outcome, focus, model = "saved", packet.focus, result.model
                inputs, outputs = result.inputTokens, result.outputTokens
                if receipt:
                    read, write = receipt.cacheReadTokens, receipt.cacheWriteTokens
        elif (attempt := AttemptUsage.load(record[-1])) is not None:
            focus, model = attempt.focus, attempt.model
            inputs, outputs = attempt.inputs, attempt.outputs
            read, write = attempt.read, attempt.write
        call = _Call(state in ("ok", "company_ok"), reserved, charged, inputs, outputs, read, write)
        yield model, focus, outcome, call


def daily_totals(db, now: datetime) -> Totals:
    today = now.astimezone(UTC).date()
    bounds = today.isoformat(), (today + timedelta(days=1)).isoformat()
    return Totals(**_totals([call for _, _, _, call in _calls(db, bounds, now)]))


def usage_detail(db, first: date, now: datetime) -> UsageDetail:
    """Each dimension counts each call once. Never split a multi-model charge or guess an unknown topic."""
    today = now.astimezone(UTC).date()
    month = first.isoformat()[:7]
    last = min((first.replace(day=28) + timedelta(days=4)).replace(day=1), today + timedelta(days=1))
    bounds = first.isoformat(), last.isoformat()
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    models = defaultdict(list)
    groups = defaultdict(list)
    if "claude_research_call" in tables:
        for model, focus, outcome, call in _calls(db, bounds, now):
            models[model].append(call)
            groups[focus, outcome].append(call)
    topics = [
        TopicUsage(
            focus=focus, outcome=outcome, **_totals(rows),
            cacheReadTokens=_reported(r.read for r in rows), cacheWriteTokens=_reported(r.write for r in rows),
            incompleteCache=sum(r.read is None or r.write is None for r in rows),
        )
        for (focus, outcome), rows in groups.items()
    ]
    sources = {}
    if "public_request_usage" in tables:
        for key, count, size in db.execute("""
            SELECT source_key, sum(attempts), sum(body_bytes) FROM public_request_usage
            WHERE day>=? AND day<? GROUP BY source_key ORDER BY source_key
        """, bounds):
            name = _source(key)
            row = sources.setdefault(name, DownloadUsage(source=name, requests=0, bytesRead=0))
            row.requests += count
            row.bytesRead += size
    return UsageDetail(month=month, models=[ModelUsage(model=model, **_totals(rows)) for model, rows in models.items()],
                       topics=sorted(topics, key=lambda r: (-r.reservedUsd, r.focus or "", r.outcome)),
                       sources=sorted(sources.values(), key=lambda r: (-r.requests, r.source)))
