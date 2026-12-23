"""Read-only investigations pinned to a published report and its completed sessions."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
from itertools import chain, pairwise
from statistics import fmean
from typing import Annotated, Literal

from pydantic import Field

from .market import VOLUME_PERIOD, current_price_session
from .models import DailyBar, Overview
from .research_agent_archive import MAX_AGE, belongs_to_topic, compare_observation, evidence_version, fingerprint, read_agent_result
from .research_agent_calculations import (
    interval_return, relative_spread, risk_change, risk_metrics, volume_metric,
)
from .research_agent_corrections import archive_corrections
from .research_agent_events import outstanding_event
from .research_agent_feedback import Feedback, review_history
from .research_agent_followups import verified_follow_ups
from .research_agent_macro import macro_change, revision_output
from .research_agent_news import archived_reference, replay_articles
from .research_agent_quotes import quote_change, same_quote
from .research_agent_retests import PendingRetest, pending_retest
from .research_agent_trace import comparison_refs
from .research_analysis import BENCHMARK_ID, BTC_ID, INDEX_ID, current_mark_status, key, macro_evidence, news_available_at
from .research_filing_comparison import available_statement, filing_comparison, filing_focus_refs
from .research_metrics import trailing_completed_closes
from .research_models import (
    AgentCheckedOutcome, AgentComparison, AgentCondition, AgentEventWindow, AgentOrigin, AgentOutcomeWindow, AgentRecovery,
    AgentRecoveredQuery, AgentSessions, AgentTaskRequest, AgentTaskResult, CalculationSample,
    EvidenceItem, InstrumentId, IntegerPeriod, MarketMark, ResearchReport,
)
from .research_store import _iso
from .research_tools import EmptyArguments, RegisteredTool, ResearchToolRegistry, ToolArguments, ToolContext, ToolOutput


def usable(item: EvidenceItem, cutoff: datetime) -> bool:
    if (item.observedAt and item.observedAt > cutoff or item.publishedAt and item.publishedAt > cutoff
            or item.eventDate and item.eventDate > cutoff.date() or item.nature == "rumor"
            or item.filing and item.filing.filed > cutoff.date()
            or item.material and item.material.filed and item.material.filed > cutoff.date()
            or item.material and item.material.financials and not available_statement(item, cutoff)):
        return False
    if item.kind == "news":
        stamp = news_available_at(item)
        return bool(stamp and stamp <= cutoff and (item.source == "demo" or item.filing or
                    item.material and item.material.has_original_detail))
    return item.value is not None and bool(item.observedAt or item.publishedAt or item.eventDate)


def valid_mark(mark: MarketMark, item: EvidenceItem, at: datetime) -> bool:
    expected = "price" if mark.category in ("equity", "crypto") else mark.category
    if (item.kind != expected or mark.evidenceId != item.id or mark.status != "fresh"
            or not belongs_to_topic(item, mark.id.removesuffix(":intraday"))
            or (mark.source, mark.unit, mark.value) != (item.source, item.unit, item.value)
            or mark.asOf and mark.asOf > at or mark.date and mark.date != item.eventDate
            or current_mark_status(mark, at, completed_equity=True) not in (None, "fresh")):
        return False
    if mark.category in ("probability", "derivative") and (not mark.asOf or mark.asOf != item.observedAt):
        return False
    if mark.category == "probability":
        return bool(mark.quality == "midpoint" and item.polymarket and item.unit == "%" and 0 <= item.value <= 100
                    and (not item.polymarket.marketEndUtc or item.polymarket.marketEndUtc > at))
    return True


def trigger_version(item: EvidenceItem) -> str:
    """Ignore retrieval versions and private annotations for scheduling, not for audit."""
    if (ref := archived_reference(item)) and not item.material.financials and not item.material.outlook:
        # A later market report may embed an article already analyzed between reports.
        return key("archive", ref.id, ref.version)
    if item.kind == "macro":
        # ALFRED's as-of query day may advance without a new data point or revision.
        return key(item.kind, item.source, item.title, item.eventDate, item.unit, item.value)
    if item.polymarket:
        market = item.polymarket
        return key(item.kind, market.conditionId, item.source, item.title, item.observedAt, item.value,
                   item.unit, market.marketEndUtc, market.rulesText)
    if item.kind == "fundamental" and item.source == "alphapilot":
        return key(item.kind, item.source, item.title, item.detail, item.publishedAt, item.unit, item.value)
    return evidence_version(item)


def missing_query(step) -> bool:
    return (step.tool in ("price_window", "relative_window", "risk_window", "volume_window", "macro_window",
                          "previous_observations", "compare_report")
            and not step.evidenceIds and step.error in (
                None, "no_fresh_snapshot", "incomplete_sessions", "incompatible_benchmark", "snapshot_mismatch",
                "missing_macro_history", "missing_volume", "invalid_volume_baseline",
            ))


def recover_comparison(engine, origin: AgentOrigin, blocked: AgentTaskResult,
                       now: datetime, *, demo: bool) -> AgentRecovery | None:
    """Probe only the prior empty, read-only archive queries. Never invoke a model to test availability."""
    if (not blocked.waitingForEvidence or blocked.status != "needs_review" or not blocked.origin
            or blocked.origin.recovery or blocked.origin.topic != origin.topic
            or blocked.origin.asOf >= origin.asOf):
        return None
    investigation = prepare(engine.store, origin, demo=demo, now=now,
                            allow_articles=bool(getattr(engine, "news_archive", None) and engine.news_archive.enabled))
    prior = [row for row in blocked.evidence if row.id in blocked.origin.evidenceIds]
    if (not investigation or fingerprint(prior) != blocked.origin.evidenceFingerprint
            or sorted(map(trigger_version, prior)) != sorted(map(trigger_version, investigation.current))):
        return None
    existing = {row.id for row in blocked.evidence}.union(origin.evidenceIds)
    context = ToolContext(engine, frozenset({"public"}), now)
    queries = []
    capacity = AgentTaskRequest.model_fields["maxToolCalls"].default
    for step in blocked.steps:
        if len(queries) >= capacity:
            break
        if not missing_query(step):
            continue
        result = investigation.registry.call(step.tool, step.arguments, context)
        refs = comparison_refs(result.evidence, existing)
        if result.status == "ok" and refs:
            queries.append(AgentRecoveredQuery(tool=step.tool, arguments=step.arguments,
                                               evidenceIds=sorted(refs), fingerprint=fingerprint(result.evidence)))
            existing.update(item.id for item in result.evidence)
    if not queries:
        return None
    return AgentRecovery(taskId=blocked.id, **queries[0].model_dump(), additionalQueries=queries[1:])


class Window(ToolArguments):
    sessions: AgentSessions = 20


class RelativeWindow(Window):
    benchmark: InstrumentId


class RiskWindow(ToolArguments):
    sessions: Annotated[Literal[5, 20, 60], IntegerPeriod] = 20
    comparison: Literal["previous"] | None = Field(default=None, exclude_if=lambda value: value is None)


class MacroWindow(ToolArguments):
    observations: Annotated[Literal[1, 3, 6, 12, 24, 60], IntegerPeriod] = 1


class Context(ToolArguments):
    kind: Literal["market", "disclosures", "macro", "related"] = "related"
    limit: int = Field(default=10, ge=1, le=24)


@dataclass
class Investigation:
    registry: ResearchToolRegistry
    current: list[EvidenceItem]
    previous: list[EvidenceItem]
    watches: list[str]
    benchmarks: list[str]
    anchors: list[EvidenceItem]
    intervening: list[EvidenceItem]
    comparison: AgentComparison | None = None
    delta: EvidenceItem | None = None
    outcomes: AgentOutcomeWindow | None = None
    feedback: Feedback = field(default_factory=Feedback)
    events: list[AgentEventWindow] = field(default_factory=list)
    filing_refs: dict[str, list[str]] = field(default_factory=dict)
    volume_signal: bool = False
    volume_ref: str | None = None
    quote_ref: str | None = None
    revision_refs: list[str] = field(default_factory=list)
    retest: PendingRetest | None = None
    previous_headline: str | None = None
    previous_check: str | None = None


def _is_anchor(mark: MarketMark, item: EvidenceItem) -> bool:
    return bool(mark.quality != "delayed" and item.value is not None and item.unit
                and ((item.kind in ("macro", "price") and item.eventDate)
                     or (item.kind in ("probability", "derivative") and item.observedAt)))


def outcome_window(db, topic: str, *, prior: AgentTaskResult | None = None, demo: bool | None = None,
                   feedback: Feedback | None = None, close: EvidenceItem | None = None) -> AgentOutcomeWindow:
    """Recompute closed conditions from the archived pair, never from the model's verdict.

    Pin prompts at the last accepted task. Later reports and corrections must
    not change the context of a retry. The topic page has no such cutoff.
    """
    cursor = ""
    args = [topic]
    settled = """CASE WHEN json_valid(t.data) THEN (
        json_extract(t.data,'$.comparison.result') IN ('met','missed')
        OR json_extract(t.data,'$.metricChecks[0].status') IN ('changed','continued')
        OR json_extract(t.data,'$.metricChecks[1].status') IN ('changed','continued')
    ) END"""
    if prior:
        # A stream of interim news must not evict settled observations.
        cursor = f"AND o.rowid <= (SELECT rowid FROM research_agent_origin WHERE task_id=?) AND {settled}"
        args.append(prior.id)
    rows = db.execute(f"""
        SELECT o.rowid, t.id, o.report_id, CASE WHEN {settled} THEN t.data END
        FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
        WHERE o.topic=? AND t.status='completed' AND t.isolated=0 {cursor}
        ORDER BY o.rowid DESC LIMIT 24
    """, args).fetchall()
    items = []
    seen = set()
    sample = {
        task_id: (seq, read_agent_result(raw, task_id, "completed", topic=topic, report_id=report_id))
        for seq, task_id, report_id, raw in rows if raw
    }
    if prior:
        # A historical page can still show a task's archived observation.
        # Only feed the model pairs whose original registration agrees.
        sample = {key: value for key, value in sample.items() if value[1]
                  and value[1].origin.asOf <= prior.origin.asOf and value[1].createdAt <= prior.createdAt}
        verified, _ = verified_follow_ups(db, sample)
        if feedback is not None:
            learned = review_history(verified, sample, close, demo=demo, cutoff=prior.origin.asOf)
            feedback.metrics, feedback.reason, feedback.sessions = learned.metrics, learned.reason, learned.sessions
        allowed = {row.taskId for row in verified if row.result in ("met", "missed")}
        sample = {key: value for key, value in sample.items() if key in allowed}
    for task_id, (_, task) in sample.items():
        if (not task or not task.comparison or task.comparison.result not in ("met", "missed")
                or prior and task.origin.asOf > prior.origin.asOf):
            continue
        check = task.comparison
        evidence = {row.id: row for row in task.evidence}
        before, after = evidence[check.condition.evidenceId], evidence[check.observedId]
        if (before.kind not in ("price", "macro", "probability", "derivative")
                or demo is not None and (before.source == "demo") != demo
                or not usable(before, task.origin.asOf) or not usable(after, task.origin.asOf)):
            continue
        date_only = before.kind in ("price", "macro")
        pair = (before.kind, before.title, before.source, before.unit, before.eventDate if date_only else before.observedAt,
                after.eventDate if date_only else after.observedAt)
        if pair in seen:
            continue
        seen.add(pair)
        delta = evidence[check.deltaId]
        items.append(AgentCheckedOutcome(
            taskId=task.id, asOf=task.origin.asOf, metric=before.title, kind=before.kind,
            expected=check.condition.direction, result=check.result, sessions=check.condition.sessions,
            observed="higher" if delta.value > 0 else "lower" if delta.value < 0 else "unchanged",
        ))
    return AgentOutcomeWindow(inspected=len(rows), items=items)


def _between(store, prior: AgentOrigin, origin: AgentOrigin, *, demo: bool):
    """Replay publications skipped by coalescing, excluding any inserted after this assignment."""
    with store.connect() as db:
        rows = db.execute("""
            SELECT id,created,json_extract(data,'$.marks') FROM research_report
            WHERE rowid > (SELECT rowid FROM research_report WHERE id=?)
              AND rowid < (SELECT rowid FROM research_report WHERE id=?)
              AND created BETWEEN ? AND ? AND json_valid(data) ORDER BY created,rowid
        """, (prior.reportId, origin.reportId, _iso(prior.asOf), _iso(origin.asOf)))
        for report_id, created, raw in rows:
            try:
                marks = [MarketMark.model_validate(m) for m in json.loads(raw) if m["id"] == origin.topic]
                if len(marks) != 1:
                    continue
                mark = marks[0]
                if (mark.source == "demo") != demo or mark.status != "fresh":
                    continue
                source = db.execute("SELECT json_extract(data,'$.evidence') FROM research_report WHERE id=?",
                                    (report_id,)).fetchone()[0]
                items = [entry for entry in json.loads(source) if entry["id"] == mark.evidenceId]
                if len(items) != 1:
                    continue
                item = EvidenceItem.model_validate(items[0])
                cutoff = datetime.fromisoformat(created)
                if usable(item, cutoff) and valid_mark(mark, item, cutoff) and _is_anchor(mark, item):
                    yield report_id, [item]
            except (KeyError, ValueError, TypeError, RecursionError):
                continue


def _archived_close(store, report_id, origin, condition, anchor, *, demo):
    """Recover the intended close, never substitute a later price or fetch a live series."""
    try:
        report = store.report(report_id)
        if not report or report.id != report_id or report.createdAt > origin.asOf:
            return None
        result = _series(store, report, origin.topic, 1, demo=demo)
        if isinstance(result, ToolOutput):
            return None
        snapshot, _ = result
        if (snapshot.marketMeta.source != anchor.source or origin.topic not in anchor.instruments
                or (snapshot.instrument.quote or snapshot.instrument.currency) != anchor.unit):
            return None
        bars = trailing_completed_closes(snapshot, report.createdAt, len(snapshot.bars))
        closes = {bar.sessionDate: bar.close for bar in bars}
        value = closes.get(condition.targetDate)
        # Split adjustments or a provider rewrite can change the entire series.
        # Require the very same baseline in the recovering archive.
        if value is None or closes.get(anchor.eventDate) != anchor.value:
            return None
        return EvidenceItem(
            id=key("target-close", report_id, snapshot.snapshotId, condition.targetDate, value),
            kind="price", title=anchor.title, source=anchor.source, instruments=[origin.topic],
            observedAt=snapshot.marketMeta.fetchedAt or snapshot.marketMeta.through,
            eventDate=condition.targetDate, value=value, unit=anchor.unit,
            detail="取自之后归档的连续日线。原基准收盘价已核对，目标日的历史值仍可能经过修订。",
        )
    except (TypeError, ValueError, RecursionError):
        return None


def _first_observation(store, prior: AgentOrigin, origin: AgentOrigin, condition: AgentCondition,
                       before: EvidenceItem, anchors: list[EvidenceItem], *, demo: bool):
    """Use the first subsequent observation, even when a later publication reverses its direction."""
    baseline = before
    revision = None
    # Intermediate versions get their own local IDs. A vendor may reuse the same
    # identifier across the baseline, the actual outcome and the latest snapshot.
    between = _between(store, prior, origin, demo=demo)
    try:
        for report_id, candidates in chain(between, [(origin.reportId, anchors)]):
            interim = report_id != origin.reportId
            if interim:
                candidates = [row.model_copy(update={"id": key("interim", report_id, evidence_version(row))})
                              for row in candidates]
            check, delta = compare_observation(condition, baseline, candidates)
            if check.result == "unobserved":
                recovered = _archived_close(store, report_id, origin, condition, baseline, demo=demo)
                if recovered:
                    candidates = [recovered]
                    check, delta = compare_observation(condition, baseline, candidates)
                    check.fromSeries = True
            if check.result in ("met", "missed"):
                additions = [baseline] if revision else []
                check.revisedInReportId = revision
                if interim or check.fromSeries:
                    check.observedInReportId = report_id
                    additions.extend(candidates)
                return check, delta, additions
            if check.result == "revision":
                baseline = next(row for row in candidates if row.id == check.observedId)
                revision = report_id
    finally:
        between.close()
    if revision and check.result == "unobserved":
        check.revisedInReportId = revision
        return check, None, [baseline]
    if revision:
        check, delta = compare_observation(condition, before, [baseline])
        if revision != origin.reportId and check.observedId:
            check.observedInReportId = revision
            return check, delta, [baseline]
    return check, delta, []


def _series(store, report: ResearchReport, topic: str, sessions: int, *, demo: bool,
            event: AgentEventWindow | None = None):
    snapshot = store.report_snapshot(report.id, topic)
    if (snapshot is None or snapshot.instrument.id != topic or snapshot.marketMeta.status != "fresh"
            or snapshot.marketMeta.through is None or snapshot.marketMeta.through > report.createdAt
            or snapshot.marketMeta.fetchedAt and snapshot.marketMeta.fetchedAt > report.createdAt
            or (snapshot.marketMeta.source == "demo") != demo):
        return ToolOutput(status="error", error="no_fresh_snapshot")
    bars = trailing_completed_closes(snapshot, report.createdAt, sessions + 1)
    if len(bars) != sessions + 1 or bars[-1].sessionDate != snapshot.bars[-1].sessionDate:
        return ToolOutput(status="error", error="incomplete_sessions")
    if not demo and bars[-1].sessionDate != current_price_session(
            snapshot.instrument.assetClass, report.createdAt, completed_equity=True):
        return ToolOutput(status="error", error="no_fresh_snapshot")
    # A report can also carry an intraday quote. Only its completed close may
    # be matched to the frozen daily series. Reject mixed versions and sources.
    mark = next((mark for mark in report.marks if mark.id == topic), None)
    if mark and (mark.status != "fresh" or mark.source != snapshot.marketMeta.source
                 or mark.category != snapshot.instrument.assetClass or mark.date != bars[-1].sessionDate
                 or mark.value != bars[-1].close or mark.unit != (snapshot.instrument.quote or snapshot.instrument.currency)
                 or mark.asOf != snapshot.marketMeta.through):
        return ToolOutput(status="error", error="snapshot_mismatch")
    if event:
        # The target can be earlier than the newest report after a pause.
        # Neither a price gap nor a later close is an acceptable substitute.
        history = trailing_completed_closes(snapshot, report.createdAt, len(snapshot.bars))
        bars = [bar for bar in history if event.entryDate <= bar.sessionDate <= event.endDate]
        if (len(bars) != sessions + 1 or bars[0].sessionDate != event.entryDate
                or bars[-1].sessionDate != event.endDate):
            return ToolOutput(status="error", error="incomplete_sessions")
    return snapshot, bars


def _window(store, report: ResearchReport, topic: str, sessions: int, *, demo: bool,
            benchmark: str | None = None, event: AgentEventWindow | None = None) -> ToolOutput:
    primary = _series(store, report, topic, sessions, demo=demo, event=event)
    if isinstance(primary, ToolOutput):
        return primary
    snapshot, bars = primary
    first, last = bars[0], bars[-1]
    dates = {"sessions": sessions, "start": str(first.sessionDate), "end": str(last.sessionDate)}
    own = _return_evidence(snapshot, bars)
    if not benchmark:
        return ToolOutput(data=dates, evidence=own)
    other = _series(store, report, benchmark, sessions, demo=demo, event=event)
    if isinstance(other, ToolOutput):
        return other
    secondary, comparison = other
    if (topic == benchmark or snapshot.instrument.assetClass != secondary.instrument.assetClass
            or (snapshot.instrument.quote or snapshot.instrument.currency)
            != (secondary.instrument.quote or secondary.instrument.currency)
            or [bar.sessionDate for bar in bars] != [bar.sessionDate for bar in comparison]):
        return ToolOutput(status="error", error="incompatible_benchmark")
    peer = _return_evidence(secondary, comparison)
    samples = [
        CalculationSample(sessionDate=end.sessionDate, leftReturn=end.close / start.close - 1,
                          rightReturn=peer_end.close / peer_start.close - 1)
        for (start, end), (peer_start, peer_end) in zip(pairwise(bars), pairwise(comparison), strict=True)
    ]
    result = relative_spread(own[0], peer[0], first.sessionDate, samples)
    return ToolOutput(data={**dates, "benchmark": benchmark}, evidence=[result, *own, *peer])


def _follow_events(store, report, topic, prior, anchors, benchmarks, registry, *, demo):
    if not prior:
        return []
    events = [row.model_copy(update={"status": "pending"}) for row in prior.eventWindows
              if outstanding_event(row, report.createdAt)]
    if not events:
        return []
    last = next((row.eventDate for row in anchors if row.kind == "price"), None)
    benchmark = next((name for name in (BENCHMARK_ID, INDEX_ID, BTC_ID) if name in benchmarks), None)
    sources = {prior.id: prior}
    evidence = {}
    for event in events:
        if not last or last < event.endDate:
            continue
        if event.sourceTaskId not in sources:
            sources[event.sourceTaskId] = store.agent_task(event.sourceTaskId)
        source = sources[event.sourceTaskId]
        if (not source or not source.origin or source.status != "completed"
                or source.origin.topic != topic or source.origin.asOf > prior.origin.asOf or event not in source.eventWindows):
            event.status = "missing"
            continue
        sample = _window(store, report, topic, event.sessions, demo=demo, event=event, benchmark=benchmark)
        if sample.status != "ok" and benchmark:
            sample = _window(store, report, topic, event.sessions, demo=demo, event=event)
        if sample.status != "ok":
            event.status = "missing"
            continue
        event.status = "observed"
        result = sample.evidence[0]
        if len(result.instruments) > 1:
            event.relativeEvidenceId = result.id
            event.returnEvidenceId = result.calculation.inputEvidenceIds[0]
        else:
            event.returnEvidenceId = result.id
        evidence.update({row.id: row for row in sample.evidence})
    if evidence:
        output = ToolOutput(data={"windows": sum(row.status == "observed" for row in events)},
                            evidence=list(evidence.values()))
        registry.register(RegisteredTool(
            "event_window", "按先前披露登记的日期复算连续收盘收益及可比基准。由系统在分析前执行。",
            EmptyArguments, lambda *_: output,
        ))
    return events


def _close_evidence(snapshot: Overview, bars: list[DailyBar]) -> list[EvidenceItem]:
    topic = snapshot.instrument.id
    source = snapshot.marketMeta.source
    symbol = snapshot.instrument.symbol
    return [
        EvidenceItem(id=key("window-price", topic, source, bar.sessionDate, bar.close), kind="price",
                     source=source, title=f"{symbol} 收盘价 · {bar.sessionDate}", instruments=[topic],
                     observedAt=snapshot.marketMeta.fetchedAt or snapshot.marketMeta.through,
                     eventDate=bar.sessionDate, value=bar.close,
                     unit=snapshot.instrument.quote or snapshot.instrument.currency)
        for bar in bars
    ]


def _return_evidence(snapshot: Overview, bars: list[DailyBar]) -> list[EvidenceItem]:
    sessions = len(bars) - 1
    first, last = bars[0], bars[-1]
    prices = _close_evidence(snapshot, [first, last])
    result = interval_return(prices[0], prices[1], sessions)
    return [result, *prices]


def _risk_window(store, report: ResearchReport, topic: str, sessions: int, *, demo: bool,
                 compare: bool = False) -> ToolOutput:
    series = _series(store, report, topic, sessions * 2 if compare else sessions, demo=demo)
    if isinstance(series, ToolOutput):
        return series
    snapshot, bars = series
    prices = _close_evidence(snapshot, bars)
    metrics = risk_metrics(prices[-sessions - 1:], snapshot.instrument.symbol)
    data = {"sessions": sessions, "start": str(prices[-sessions - 1].eventDate), "end": str(prices[-1].eventDate)}
    if compare:
        previous = risk_metrics(prices[:sessions + 1], snapshot.instrument.symbol)
        drawdown = risk_change(metrics[0], previous[0])
        volatility = risk_change(metrics[2], previous[2])
        if not drawdown or not volatility:
            return ToolOutput(status="error", error="incomplete_sessions")
        data.update(previousStart=str(prices[0].eventDate), previousEnd=data["start"])
        metrics.extend([drawdown, volatility, *previous])
    return ToolOutput(data=data, evidence=[*metrics, *prices])


def _volume_window(store, report: ResearchReport, topic: str, *, demo: bool) -> ToolOutput:
    series = _series(store, report, topic, VOLUME_PERIOD, demo=demo)
    if isinstance(series, ToolOutput):
        return series
    snapshot, bars = series
    source = snapshot.marketMeta.source
    instrument = snapshot.instrument
    unit = instrument.base if instrument.assetClass == "crypto" else "股"
    if not unit or any(bar.volume is None for bar in bars):
        return ToolOutput(status="error", error="missing_volume",
                          limitations=["缺少完整成交量或成交单位，不能把缺报视作零。"])
    volumes = [EvidenceItem(
        id=key("window-volume", topic, source, unit, bar.sessionDate, float(bar.volume)), kind="volume",
        title=f"{instrument.symbol} 成交量 · {bar.sessionDate}", instruments=[topic], value=bar.volume,
        source=source, unit=unit, eventDate=bar.sessionDate,
        observedAt=snapshot.marketMeta.fetchedAt or snapshot.marketMeta.through,
    ) for bar in bars]
    ratio = volume_metric(volumes, topic)
    if not ratio:
        return ToolOutput(status="error", error="invalid_volume_baseline",
                          limitations=["成交量历史不连续或均量无法用于比较。"])
    average = fmean(bar.volume for bar in bars[:-1])
    points = [row for row in snapshot.indicators if row.sessionDate == bars[-1].sessionDate]
    if (len(points) != 1 or points[0].volumeAvg20 != round(average, 6)
            or points[0].relativeVolume20 != round(ratio.value, 6)):
        return ToolOutput(status="error", error="snapshot_mismatch",
                          limitations=["逐日成交量无法复现原报告使用的指标。"])
    return ToolOutput(data={"sessions": VOLUME_PERIOD, "baselineMean": average, "current": bars[-1].volume,
                            "unit": unit}, evidence=[ratio, *volumes])


def _macro_window(store, origin: AgentOrigin, anchor: EvidenceItem, count: int) -> ToolOutput:
    """Use one source batch. An archived as-of vintage is not a first-release series."""
    batch = store.source_batch(origin.reportId)
    matches = [series for series in batch.macro if series.id == origin.topic]
    if len(matches) != 1 or len(matches[0].observations) < count + 1:
        return ToolOutput(status="error", error="missing_macro_history")
    series = matches[0]
    status = batch.macro_status(series.id)
    source = status.source if status else f"fred:{series.id}"
    fetched = status.fetchedAt if status else origin.asOf
    if (anchor.source != source or status and status.status != "fresh"
            or fetched and fetched > origin.asOf):
        return ToolOutput(status="error", error="snapshot_mismatch")
    points = series.observations[-(count + 1):]
    if (any(not point.date <= point.vintageDate <= origin.asOf.date() for point in points)
            or any(a.date >= b.date for a, b in pairwise(points))):
        return ToolOutput(status="error", error="snapshot_mismatch")
    items = [macro_evidence(series, point, fetched, source) for point in points]
    if evidence_version(items[-1]) != evidence_version(anchor):
        return ToolOutput(status="error", error="snapshot_mismatch")
    change = macro_change(origin.topic, items)
    return ToolOutput(data={"series": origin.topic, "observations": count, "start": str(items[0].eventDate),
                            "end": str(anchor.eventDate), "vintageDates": [str(point.vintageDate) for point in points]},
                      evidence=[change, *items])


def _comparison_version(item: EvidenceItem) -> str:
    # A new vendor ID or as-of query is not independent corroboration. The
    # archive still retains the ID and retrieval time of each real revision.
    if item.kind == "price" and item.eventDate:
        return key(item.source, item.kind, item.title, sorted(item.instruments), item.eventDate, item.unit, item.value)
    return trigger_version(item)


def _context(report: ResearchReport, origin: AgentOrigin, args: Context, known: set[str],
             *, demo: bool, allow_articles: bool) -> ToolOutput:
    current = set(origin.evidenceIds)
    related = {ref for signal in report.signals if current.intersection(signal.evidenceIds)
               for ref in signal.evidenceIds}
    previous = {row.previousEvidenceId for row in report.changes if row.evidenceId in current}
    marks = {mark.evidenceId: mark for mark in report.marks}
    pool = []
    for item in report.evidence:
        if (item.id in current or (item.source == "demo") != demo or not usable(item, report.createdAt)
                or not allow_articles and archived_reference(item)):
            continue
        mark = marks.get(item.id)
        if mark and not valid_mark(mark, item, report.createdAt) or not mark and item.kind == "probability":
            continue
        if item.id not in previous and not mark and item.kind not in ("news", "fundamental"):
            continue
        if args.kind == "market" and item.kind not in ("price", "probability", "derivative"):
            continue
        if args.kind == "macro" and item.kind != "macro":
            continue
        if args.kind == "disclosures" and item.kind not in ("news", "fundamental"):
            continue
        same = bool(set(origin.instruments).intersection(item.instruments))
        benchmark = bool({BENCHMARK_ID, BTC_ID, INDEX_ID}.intersection(item.instruments))
        rank = (0 if item.id in previous else 1 if item.id in related else 2 if same else
                3 if benchmark else 4 if item.kind == "macro" else 5)
        if args.kind == "disclosures" and not (same or item.id in related):
            continue
        if args.kind != "related" or rank < 5:
            pool.append((rank, item))
    selected = []
    seen = set(known)
    for _, item in sorted(pool, key=lambda row: row[0]):
        version = _comparison_version(item)
        if version not in seen:
            selected.append(item)
            seen.add(version)
        if len(selected) >= args.limit:
            break
    return ToolOutput(data={"count": len(selected), "asOf": report.createdAt.isoformat()}, evidence=selected,
                      limitations=[] if selected else ["本次归档中没有符合筛选的其他证据。"])


def _earlier_marks(store, origin: AgentOrigin, *, demo: bool):
    # Read only the original versions in earlier reports, never today's global evidence index.
    with store.connect() as db:
        rows = db.execute("""
            SELECT id,created,json_extract(data,'$.evidence'),json_extract(data,'$.marks')
            FROM research_report WHERE created < ? AND json_valid(data)
            AND rowid < (SELECT rowid FROM research_report WHERE id=?)
            ORDER BY created DESC, rowid DESC LIMIT 24
        """, (_iso(origin.asOf), origin.reportId))
        for report_id, created, evidence, marks in rows:
            try:
                as_of = datetime.fromisoformat(created)
                selected = [m for m in json.loads(marks) if m["id"] == origin.topic]
                if len(selected) != 1:
                    continue
                mark = MarketMark.model_validate(selected[0])
                matches = [raw for raw in json.loads(evidence) if raw["id"] == mark.evidenceId]
                if len(matches) != 1:
                    continue
                item = EvidenceItem.model_validate(matches[0])
                if ((item.source == "demo") != demo or not usable(item, as_of)
                        or not valid_mark(mark, item, as_of)):
                    continue
            except (KeyError, ValueError, TypeError, RecursionError):
                continue
            yield report_id, item


def _macro_revision(store, origin: AgentOrigin, current: EvidenceItem, *, demo: bool) -> ToolOutput | None:
    # Use only the nearest published version seen before this report. A
    # different source or a skipped period is not a comparable revision.
    prior = next(_earlier_marks(store, origin, demo=demo), None)
    if not prior or prior[1].source != current.source:
        return None
    report_id, previous = prior
    revised = current
    if previous.eventDate != current.eventDate:
        measured = _macro_window(store, origin, current, 1)
        if measured.status != "ok" or len(measured.evidence) != 3:
            return None
        revised = measured.evidence[1]
    result = revision_output(origin.topic, origin.asOf, report_id, previous, revised, current)
    return ToolOutput(data=result.data, evidence=result.evidence) if result else None


def _quote_window(store, origin: AgentOrigin, current: EvidenceItem, seeded: list[EvidenceItem],
                  *, demo: bool) -> ToolOutput:
    existing = {item.id: item for item in seeded}
    for report_id, item in _earlier_marks(store, origin, demo=demo):
        # Never bridge a change of contract terms, a revision or an out-of-order book.
        if not same_quote(origin.topic, current, item) or item.observedAt > current.observedAt:
            break
        if item.observedAt == current.observedAt:
            if item.value != current.value:
                break
            continue
        if item.id in existing and existing[item.id] != item:
            item = item.model_copy(update={"id": key("historical", report_id, item.id, item.observedAt, item.value)})
        delta = quote_change(origin.topic, current, item)
        if delta:
            return ToolOutput(data={"observations": 2}, evidence=[delta, current, item])
        break
    return ToolOutput(data={"observations": 1}, limitations=["没有更早且同口径的有效报价快照。"])


def _history(store, origin: AgentOrigin, known: set[str], reserved: set[str], *, demo: bool) -> ToolOutput:
    items = {}
    seen = set(known)
    for report_id, item in _earlier_marks(store, origin, demo=demo):
        version = _comparison_version(item)
        if version in seen:
            continue
        if item.id in reserved or item.id in items:
            item = item.model_copy(update={"id": key("historical", report_id, evidence_version(item))})
        items[item.id] = item
        seen.add(version)
        if len(items) >= 5:
            break
    return ToolOutput(data={"observations": len(items)}, evidence=list(items.values()),
                      limitations=[] if items else ["同一对象没有更早的可比观测。"])


def prepare(store, origin: AgentOrigin, *, demo: bool, now: datetime | None = None,
            allow_articles: bool = False) -> Investigation | None:
    if now and not now - MAX_AGE <= (origin.reportAsOf or origin.asOf) <= origin.asOf <= now:
        return None
    report = store.report(origin.reportId)
    if (not report or report.id != origin.reportId or len({row.id for row in report.evidence}) != len(report.evidence)
            or origin.articleVersions and (demo or not allow_articles)):
        return None
    stories = replay_articles(store, origin, report.createdAt)
    if (stories is None or not {item.id for item in stories} <= set(origin.evidenceIds)
            or stories and not any(item.id in origin.evidenceIds and origin.topic in item.instruments
                                   for item in report.evidence)):
        return None
    rows = {item.id: item for item in report.evidence if (item.source == "demo") == demo
            and (allow_articles or not archived_reference(item)) and usable(item, report.createdAt)}
    if any(item.id in rows and rows[item.id] != item for item in stories):
        return None
    rows.update({item.id: item for item in stories if usable(item, origin.asOf)})
    focus = set(origin.focusEvidenceIds or origin.newEvidenceIds or origin.evidenceIds)
    if not (focus <= set(origin.newEvidenceIds or origin.evidenceIds) <= set(origin.evidenceIds) <= rows.keys()):
        return None
    current = [rows[ref] for ref in origin.evidenceIds]
    if origin.evidenceFingerprint and origin.evidenceFingerprint != fingerprint(current):
        return None
    marks_by_ref = {mark.evidenceId: mark for mark in report.marks if mark.id.removesuffix(":intraday") == origin.topic}
    for item in current:
        if item.kind in ("news", "fundamental"):
            if origin.topic not in item.instruments:
                return None
            continue
        mark = marks_by_ref.get(item.id)
        if not mark or not valid_mark(mark, item, report.createdAt):
            return None
        if now and item.id in focus and not valid_mark(mark, item, now):
            return None
    previous = []
    anchors = [item for item in current if (mark := marks_by_ref.get(item.id))
               and mark.id == origin.topic and _is_anchor(mark, item)]
    intervening = []
    comparison = delta = outcomes = prior = None
    feedback = Feedback()
    previous_headline = previous_check = retest = None
    if origin.previousTaskId:
        prior = store.agent_task(origin.previousTaskId)
        if (not prior or not prior.origin or prior.status != "completed" or prior.origin.topic != origin.topic
                or prior.origin.asOf > origin.asOf or not prior.reading):
            return None
        # The queue's display strings can be stale or edited. Rebuild the
        # prompt from the verified source without changing the registration.
        previous_headline = prior.reading.headline
        previous_check = prior.reading.nextChecks[0].text
        for correction in archive_corrections(prior):
            if "标题" in correction.locations:
                previous_headline = correction.text
            if "下一步核查第 1 条" in correction.locations:
                previous_check = correction.text
        refs = {ref for claim in [*prior.reading.summary, *prior.reading.nextChecks] for ref in claim.evidenceIds}
        # Do not carry the whole ancestry, or promote a past comparison into the old primary observation.
        baseline = refs.intersection(prior.origin.evidenceIds)
        condition = prior.tracking.condition if prior.tracking else None
        if condition:
            baseline.add(condition.evidenceId)
        retest = pending_retest(store, prior, anchors)
        for item in prior.evidence:
            if (item.id not in baseline or (item.source == "demo") != demo or not usable(item, prior.origin.asOf)
                    or not allow_articles and archived_reference(item)):
                continue
            was_anchor = condition and condition.evidenceId == item.id
            if item.id in rows and (was_anchor and item != rows[item.id] or evidence_version(item) != evidence_version(rows[item.id])):
                # A corrected release can keep its provider ID. Preserve both versions in this task.
                item = item.model_copy(update={"id": key("prior", prior.id, evidence_version(item))})
            if was_anchor:
                comparison, delta, intervening = _first_observation(
                    store, prior.origin, origin, condition, item, anchors, demo=demo,
                )
            previous.append(item)
        if retest and (close := retest.anchor):
            # A news-only assignment or unavailable measurement may have lost
            # the original close. Recover it from the registration, never a revision.
            if (close.source == "demo") != demo or not usable(close, prior.origin.asOf):
                return None
            if not any(evidence_version(item) == evidence_version(close) for item in previous):
                if any(item.id == close.id and item != close for item in [*rows.values(), *previous]):
                    close = close.model_copy(update={"id": key("prior", retest.check.sourceTaskId, evidence_version(close))})
                previous.insert(0, close)
        if condition and comparison is None:
            return None
        with store.connect() as db:
            fresh_close = next((row for row in anchors if row.kind == "price" and row.id in origin.newEvidenceIds
                                and row.title.endswith("收盘价")), None)
            outcomes = outcome_window(db, origin.topic, prior=prior, demo=demo, feedback=feedback, close=fresh_close)
    seeded = [*current, *previous, *intervening]
    known = {_comparison_version(item) for item in seeded}
    reserved = {item.id for item in seeded}.union(rows)
    registry = ResearchToolRegistry()
    registry.register(RegisteredTool(
        "compare_report", "在触发报告内查找关联信号、前值、基准、披露或宏观观测，不含触发证据本身。",
        Context, lambda _, args: _context(report, origin, args, known, demo=demo, allow_articles=allow_articles),
    ))
    registry.register(RegisteredTool(
        "previous_observations", "核对同一对象的其他历史观测，排除已有基准和相同值的重复采集。按原报告排序，间隔不一定相同。",
        EmptyArguments, lambda _, args: _history(store, origin, known, reserved, demo=demo),
    ))
    quote = next((item for item in anchors if item.kind in ("probability", "derivative")), None)
    if quote:
        registry.register(RegisteredTool(
            "quote_change", "按同一结果、同一规则或合约指标，核对两次有效快照的差额。",
            EmptyArguments, lambda _, args: _quote_window(store, origin, quote, seeded, demo=demo),
        ))
    watches = {"any", *(row.kind for row in current)}
    benchmarks = []
    filings = [row for row in current if available_statement(row, origin.asOf)]
    if filings:
        comparison_table = filing_comparison(filings)
        registry.register(RegisteredTool(
            "filing_comparison", "核对本次 SEC 披露中的同表对照。先返回可比科目差额，再列本期和对照原值。非独立信源。",
            EmptyArguments, lambda _, args: comparison_table,
        ))
    macro = next((row for row in anchors if row.kind == "macro"), None)
    if macro:
        if revision := _macro_revision(store, origin, macro, demo=demo):
            registry.register(RegisteredTool(
                "macro_revision", "核对同一统计期旧版与本版，并拆分后续观测变化和修订。",
                EmptyArguments, lambda *_: revision,
            ))
        registry.register(RegisteredTool(
            "macro_window", "在本次归档的宏观序列内回溯指定次数的观测，计算原始变化量。间隔不保证相等。",
            MacroWindow, lambda _, args: _macro_window(store, origin, macro, args.observations),
        ))
    volume_signal = False
    if origin.topic in origin.instruments:
        watches.update(("price", "news", "fundamental"))
        registry.register(RegisteredTool(
            "price_window", "按原报告的标的快照复算连续完整日线的区间收益率，并返回期初、期末收盘证据。",
            Window, lambda _, args: _window(store, report, origin.topic, args.sessions, demo=demo),
        ))
        registry.register(RegisteredTool(
            "risk_window", "前三项为最大回撤、期末回撤、日收益波动率。仅比较前期时传 comparison=previous，追加回撤与波动率差、前期指标及逐日输入。",
            RiskWindow, lambda _, args: _risk_window(store, report, origin.topic, args.sessions, demo=demo,
                                                      compare=args.comparison == "previous"),
        ))
        prices = {row.id for row in anchors if row.kind == "price"}
        if prices:
            registry.register(RegisteredTool(
                "volume_window", "复算成交量相对此前 20 期均量的倍数。首项为倍数，原值按日期排列。不能推断买卖方向。",
                EmptyArguments, lambda _, args: _volume_window(store, report, origin.topic, demo=demo),
            ))
            changed = prices.intersection(origin.newEvidenceIds or origin.evidenceIds)
            volume_signal = any(signal.kind == "volume" and origin.topic in signal.instruments
                                and changed.intersection(signal.evidenceIds) for signal in report.signals)
        marks = {mark.id: mark for mark in report.marks if mark.category in ("equity", "crypto")
                 and mark.evidenceId in rows and valid_mark(mark, rows[mark.evidenceId], report.createdAt)}
        anchor = marks.get(origin.topic)
        if anchor:
            benchmarks = [instrument for instrument, mark in marks.items()
                          if instrument != origin.topic and mark.category == anchor.category and mark.unit == anchor.unit
                          and not instrument.endswith(":intraday")]
        if benchmarks:
            def compare(_, args):
                if args.benchmark not in benchmarks:
                    return ToolOutput(status="error", error="incompatible_benchmark")
                return _window(store, report, origin.topic, args.sessions, demo=demo, benchmark=args.benchmark)

            registry.register(RegisteredTool(
                "relative_window", "从 benchmarks 选择同期基准，复算区间收益差和双方逐日收益，排查市场共振。",
                RelativeWindow, compare,
            ))
    if origin.volumeSignal != volume_signal:
        return None
    events = _follow_events(store, report, origin.topic, prior, anchors, benchmarks, registry, demo=demo)
    return Investigation(registry=registry, current=current, previous=previous, events=events, feedback=feedback,
                         previous_headline=previous_headline, previous_check=previous_check,
                         retest=retest,
                         filing_refs=filing_focus_refs(origin, filings), volume_signal=volume_signal,
                         watches=sorted(watches), benchmarks=benchmarks, anchors=anchors,
                         comparison=comparison, delta=delta, intervening=intervening, outcomes=outcomes)
