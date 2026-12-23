"""Validate completed research before publishing it or reusing it as a baseline."""

from datetime import timedelta
from graphlib import TopologicalSorter

from .research_agent_calculations import (
    OBSERVATION_FORMULA, VOLUME_FORMULA, cross_checks, direction_checks, session_target, valid_calculations,
)
from .research_agent_events import valid_windows
from .research_agent_text import check_condition_text, check_content
from .research_agent_quotes import QUOTE_FORMULAS
from .research_agent_retests import valid_retests
from .research_agent_trace import valid_trace
from .research_analysis import key
from .research_filing_comparison import cites_filing, filing_focus_refs
from .research_models import AgentComparison, AgentCondition, AgentModelCall, AgentTaskResult, CalculationTrace, EvidenceItem

MAX_AGE = timedelta(hours=48)


def evidence_version(item: EvidenceItem) -> str:
    """Fetching the same observation again is not a revision. Content changes under a stable ID are."""
    return key(item.model_dump_json(exclude={"observedAt", "url", "instruments"}))


def fingerprint(items: list[EvidenceItem]) -> str:
    return key(*sorted(evidence_version(item) for item in items))


def belongs_to_topic(item: EvidenceItem, topic: str) -> bool:
    if item.kind == "price":
        return item.instruments == [topic]
    if item.kind in ("news", "fundamental"):
        return topic in item.instruments
    if item.kind == "probability":
        return bool(item.polymarket and topic.startswith(item.polymarket.conditionId + ":"))
    return item.kind in ("macro", "derivative")


def _condition_valid(condition: AgentCondition, evidence: dict[str, EvidenceItem], topic: str) -> bool:
    value = evidence.get(condition.evidenceId)
    if (not value or value.value is None or not value.unit or not belongs_to_topic(value, topic)
            or value.kind not in ("price", "macro", "probability", "derivative")
            or not (value.eventDate if value.kind in ("macro", "price") else value.observedAt)):
        return False
    if condition.sessions is None:
        return condition.targetDate is None
    return bool(condition.targetDate and session_target(value, condition.sessions) == condition.targetDate)


def compare_observation(condition: AgentCondition, before: EvidenceItem,
                        anchors: list[EvidenceItem]) -> tuple[AgentComparison, EvidenceItem | None]:
    """Evaluate one comparable observation. A same-period edit never resolves a forecast."""
    candidates = [item for item in anchors if item.kind == before.kind]
    check = AgentComparison(condition=condition.model_copy(update={"evidenceId": before.id}), result="pending")
    if not candidates:
        return check, None
    comparable = [item for item in candidates if (item.source, item.unit, item.title) ==
                  (before.source, before.unit, before.title)]
    if len(comparable) != 1 or before.value is None:
        check.result = "incomparable"
        return check, None
    after = comparable[0]
    if (after.value is None
            or before.kind in ("price", "derivative") and before.instruments != after.instruments
            or before.kind == "probability" and (
                not before.polymarket or not after.polymarket
                or before.polymarket.model_dump(exclude={"association"}) != after.polymarket.model_dump(exclude={"association"})
            )):
        check.result = "incomparable"
        return check, None
    by_day = before.kind in ("price", "macro")
    start = before.eventDate if by_day else before.observedAt
    end = after.eventDate if by_day else after.observedAt
    if start is None or end is None or start > end:
        check.result = "incomparable"
        return check, None
    if start == end and before.value == after.value:
        return check, None
    if condition.targetDate and end > start and end != condition.targetDate:
        if end > condition.targetDate:
            check.result = "unobserved"
        return check, None
    check.observedId = after.id
    delta = after.value - before.value
    direction = "higher" if delta > 0 else "lower" if delta < 0 else "unchanged"
    check.result = "revision" if start == end else "met" if direction == condition.direction else "missed"
    check.deltaId = key("observation-delta", before.id, after.id, delta)
    observation = EvidenceItem(
        id=check.deltaId, title=f"{after.title} · 相对核查基准的变化量", kind="calculation", source=after.source,
        instruments=after.instruments, observedAt=after.observedAt, eventDate=after.eventDate,
        value=delta, unit="个百分点" if after.unit == "%" else after.unit,
        detail=f"比较 {start.isoformat()} 与 {end.isoformat()} 的原始观测。相同期间的修订不计为新一期验证。",
        calculation=CalculationTrace(formula=OBSERVATION_FORMULA, inputEvidenceIds=[after.id, before.id]),
    )
    return check, observation


def review_issue(primary: str | None, reviewer: str | None, calls: list[AgentModelCall]) -> str | None:
    """A second configured model requires distinct service receipts on this attempt."""
    last = calls[-1] if calls else None
    if not reviewer:
        if last and last.phase == "challenge" and last.requestedModel and last.requestedModel != primary:
            return "复核回执与登记的模型不一致。"
        return None
    if not last or last.phase != "challenge" or last.outcome != "final" or last.requestedModel != reviewer:
        return "缺少指定复核模型的完成回执。"
    current = [row for row in calls if row.attempt == last.attempt]
    draft = next((row for row in reversed(current) if row.phase == "analysis" and row.outcome == "final"), None)
    if (not draft or draft.round >= last.round or draft.requestedModel != primary
            or any(row.requestedModel != (primary if row.phase == "analysis" else reviewer) for row in current)):
        return "调查和复核回执与本次请求的模型不匹配。"
    if not draft.reportedModel or not last.reportedModel:
        return "已指定另一复核模型，但服务未返回可核对的模型名。请检查网关是否回传 model。"
    names = {row.reportedModel.casefold() for row in current if row.phase == "analysis" and row.reportedModel}
    if any(row.phase == "challenge" and row.reportedModel and row.reportedModel.casefold() in names for row in current):
        return "调查和复核返回了相同的模型名。请检查模型路由，或清空复核模型设置后重试。"
    return None


def _valid_finding(task: AgentTaskResult) -> bool:
    reading, origin = task.reading, task.origin
    if not reading or not reading.summary:
        # Early manual jobs could finish with no conclusion. They are never baselines.
        return origin is None
    evidence = {item.id: item for item in task.evidence}
    if len(evidence) != len(task.evidence) or "" in evidence:
        return False
    claims = [*reading.summary, *reading.risks, *reading.nextChecks, *reading.pendingJudgments]
    if any(not set(claim.evidenceIds) <= evidence.keys() for claim in claims):
        return False
    # A formula is not reproducible if one of its inputs is missing or circular.
    graph = TopologicalSorter()
    for item in task.evidence:
        if item.calculation:
            inputs = item.calculation.inputEvidenceIds
            if not inputs or not set(inputs) <= evidence.keys():
                return False
            graph.add(item.id, *inputs)
    graph.prepare()
    if not origin:
        return True
    if review_issue(task.model, task.reviewModel, task.modelCalls):
        return False
    check_content(reading, evidence, automatic=True)
    check_condition_text(reading, task.comparison)
    if (not task.tracking or not reading.risks or not reading.nextChecks
            or not task.reviews or task.reviews[-1].outcome != "verified"
            or bool(origin.previousTaskId) == (task.tracking.verdict == "initial")
            or task.tracking.condition and (
                not _condition_valid(task.tracking.condition, evidence, origin.topic)
                or task.tracking.watch != evidence[task.tracking.condition.evidenceId].kind
            )):
        return False
    focus = set(origin.focusEvidenceIds or origin.newEvidenceIds or origin.evidenceIds)
    if (not focus <= set(origin.newEvidenceIds or origin.evidenceIds) <= set(origin.evidenceIds) <= evidence.keys()
            or any(not belongs_to_topic(evidence[ref], origin.topic) for ref in origin.evidenceIds)
            or not any(focus.intersection(claim.evidenceIds) for claim in reading.summary)):
        return False
    if (origin.evidenceFingerprint
            and origin.evidenceFingerprint != fingerprint([evidence[ref] for ref in origin.evidenceIds])):
        return False
    if not valid_calculations(task, evidence) or not valid_windows(task, evidence):
        return False
    cited = {ref for claim in [*reading.summary, *reading.risks] for ref in claim.evidenceIds}
    if not valid_trace(task, evidence, cited):
        return False
    quotes = [item for item in evidence.values() if item.calculation and item.calculation.formula in QUOTE_FORMULAS]
    quote_steps = [step for step in task.steps if step.tool == "quote_change" and step.status == "ok"]
    if quotes or quote_steps:
        if len(quotes) != 1 or len(quote_steps) != 1:
            return False
        change, step = quotes[0], quote_steps[0]
        if (step.requestedBy != "system" or step.status != "ok" or step.arguments or change.id not in cited
                or step.evidenceIds != [change.id, *change.calculation.inputEvidenceIds]):
            return False
    if not valid_retests(task, evidence, cited):
        return False
    if any(review.directionChecks for review in task.reviews[:-1]):
        return False
    if checked := task.reviews[-1].directionChecks:
        if (len(reading.risks) < 2 or direction_checks(task.evidence, cited) != checked
                or not {check.evidenceId for check in checked}.intersection(reading.risks[-1].evidenceIds)):
            return False
    if recovery := origin.recovery:
        if not cited.intersection(recovery.evidenceIds):
            return False
        known = set()
        for query in recovery.queries:
            matched = [step for step in task.steps if step.requestedBy == "system" and step.status == "ok"
                       and step.tool == query.tool and step.arguments == query.arguments]
            if len(matched) != 1 or known.intersection(query.evidenceIds):
                return False
            ids = matched[0].evidenceIds
            if (not set(query.evidenceIds) <= set(ids)
                    or fingerprint([evidence[ref] for ref in ids]) != query.fingerprint):
                return False
            known.update(ids)
    if origin.volumeSignal and not any(
        item.id in cited and item.calculation and item.calculation.formula == VOLUME_FORMULA
        and round(item.value, 6) >= 2 for item in task.evidence
    ):
        return False
    filing_refs = filing_focus_refs(origin, [evidence[ref] for ref in origin.evidenceIds])
    if (not cites_filing(filing_refs, reading)
            or task.crossChecks != cross_checks(task.evidence, origin)
            or any(not set(check.evidenceIds) <= cited for check in task.crossChecks)):
        return False
    check = task.comparison
    if not check:
        return True
    before = evidence.get(check.condition.evidenceId)
    if not origin.previousTaskId or not _condition_valid(check.condition, evidence, origin.topic):
        return False
    if check.result == "unobserved" and not check.condition.targetDate:
        return False
    if check.result in ("pending", "incomparable", "unobserved"):
        return not check.observedId and not check.deltaId and task.tracking.verdict == "inconclusive"
    after = evidence.get(check.observedId)
    if not after:
        return False
    actual, delta = compare_observation(check.condition, before, [after])
    if (actual.result != check.result or not delta or check.deltaId != delta.id
            or evidence.get(delta.id) != delta):
        return False
    if check.result == "revision":
        return task.tracking.verdict == "inconclusive"
    if check.result == "missed" and task.tracking.verdict == "supported":
        return False
    return any({before.id, after.id} <= set(claim.evidenceIds) for claim in reading.summary)


def valid_finding(task: AgentTaskResult) -> bool:
    try:
        return _valid_finding(task)
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, RecursionError, ArithmeticError):
        return False


def read_agent_result(data, task_id: str, status: str, *, topic: str | None = None,
                      report_id: str | None = None) -> AgentTaskResult | None:
    """Read complete evidence first. Drop heavy fields only after checking the links."""
    try:
        task = AgentTaskResult.model_validate_json(data)
        # Response-only fields are derived from the full record, never stored input.
        if (task.evidenceNumbers or task.archiveWarnings or task.archiveCorrections
                or task.id != task_id or task.status != status
                or (topic is None) != (task.origin is None)):
            return None
        if topic is not None and (not task.origin or task.origin.topic != topic or task.origin.reportId != report_id):
            return None
        if status == "completed" and not valid_finding(task):
            return None
        return task
    except (TypeError, ValueError, RecursionError):
        return None
