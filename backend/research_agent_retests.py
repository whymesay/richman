"""Repeat a published measurement on a later close without changing its basis."""

from dataclasses import dataclass
from datetime import date
import json
import re

from .research_agent_calculations import (
    DRAWDOWN_CHANGE, DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA, RETURN_FORMULA, SPREAD_FORMULA,
    VOLATILITY_CHANGE, VOLUME_FORMULA, direction_checks, drawdown_bounds, session_target,
)
from .research_analysis import key
from .research_models import (
    AgentMetricCheck, AgentRetestRequest, AgentTaskResult, AgentTaskStep, AgentTracking, EvidenceItem, Reading,
)


@dataclass(frozen=True)
class PendingRetest:
    check: AgentMetricCheck
    next_close: date | None
    anchor: EvidenceItem | None = None


def latest_close(items: list[EvidenceItem]) -> date | None:
    # Both completed and delayed intraday quotes can be in the same report.
    # price_marks names the daily series explicitly. Never use the later
    # date of an intraday observation to mature an earlier daily check.
    return max((item.eventDate for item in items if item.kind == "price" and item.eventDate
                and item.title.endswith("收盘价")), default=None)


def outstanding_metric(task: AgentTaskResult) -> AgentMetricCheck | None:
    # A completed comparison closes a registration. A data gap does not.
    # Prefer any newer explicit registration in older archives.
    for state in ("pending", "unavailable", "incomparable"):
        for check in task.metricChecks:
            if check.status == state:
                return check.model_copy(update={"status": "pending"})
    return None


def pending_retest(store, prior: AgentTaskResult | None, anchors: list[EvidenceItem]) -> PendingRetest | None:
    if not prior or not (check := outstanding_metric(prior)):
        return None
    source = prior if prior.id == check.sourceTaskId else store.agent_task(check.sourceTaskId)
    if (not source or source.status != "completed" or not source.origin or source.origin.topic != prior.origin.topic
            or check not in source.metricChecks or source.origin.asOf > prior.origin.asOf):
        raise ValueError("invalid_retest_source")
    anchor = next((row for row in source.evidence if row.id in source.origin.evidenceIds and row.kind == "price"
                   and row.instruments == [prior.origin.topic] and row.title.endswith("收盘价")
                   and row.eventDate == check.eventDate), None)
    end = latest_close(anchors)
    return PendingRetest(check, end if end and end > check.eventDate else None, anchor)


def supports_metric(step: AgentTaskStep, item: EvidenceItem, rows: dict[str, EvidenceItem], topic: str) -> bool:
    if (step.status != "ok" or not item.calculation or item.instruments[:1] != [topic]
            or item.id not in step.evidenceIds or item.value is None or not item.unit or not item.eventDate):
        return False
    formula, inputs = item.calculation.formula, item.calculation.inputEvidenceIds
    args = step.arguments
    if step.tool == "volume_window":
        return not args and formula == VOLUME_FORMULA
    n = args.get("sessions")
    if type(n) is not int or n not in (1, 5, 20, 60):
        return False
    if step.tool in ("relative_window", "price_window"):
        if step.tool == "relative_window":
            relative = rows[step.evidenceIds[0]]
            if (not relative.calculation or relative.calculation.formula != SPREAD_FORMULA
                    or relative.instruments != [topic, args.get("benchmark")]
                    or set(args) != {"sessions", "benchmark"}):
                return False
            if relative.id == item.id:
                window = item.calculation.window
                return bool(window and window.sampleCount == n)
            if item.id != relative.calculation.inputEvidenceIds[0]:
                return False
        elif set(args) != {"sessions"}:
            return False
        return (formula == RETURN_FORMULA and len(inputs) == 2
                and session_target(rows[inputs[0]], n) == item.eventDate)
    if step.tool != "risk_window" or n == 1 or args not in ({"sessions": n}, {"sessions": n, "comparison": "previous"}):
        return False
    if formula in (DRAWDOWN_CHANGE, VOLATILITY_CHANGE):
        if "comparison" not in args or len(inputs) != 2 or not rows[inputs[0]].calculation:
            return False
        inputs = rows[inputs[0]].calculation.inputEvidenceIds
    elif formula not in (DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA):
        return False
    return len(inputs) == n + 1 and rows[inputs[-1]].eventDate == item.eventDate


def input_sources(item: EvidenceItem, rows: dict[str, EvidenceItem]) -> tuple:
    leaves = set()
    stack = [item]
    seen = set()
    while stack:
        row = stack.pop()
        if row.id in seen:
            continue
        seen.add(row.id)
        if row.calculation:
            stack.extend(rows[ref] for ref in row.calculation.inputEvidenceIds)
        else:
            leaves.add((tuple(row.instruments), row.source, row.unit or ""))
    return tuple(sorted(leaves))


def _method(check: AgentMetricCheck, item: EvidenceItem, rows: dict[str, EvidenceItem]) -> str:
    """Bind the baseline and require the same instruments, vendors, currencies and formula."""
    return key(
        "metric-retest", check.sourceTaskId, check.sourceEvidenceId, check.title, check.value,
        check.unit, check.eventDate, check.referenceValue, check.test, check.tool,
        json.dumps(check.arguments, sort_keys=True), item.instruments, item.source,
        item.title, item.unit, item.calculation.formula, list(input_sources(item, rows)),
    )


def schedule_retest(task_id: str, topic: str, request: AgentRetestRequest, through: date | None,
                    evidence: list[EvidenceItem], steps: list[AgentTaskStep]) -> AgentMetricCheck | None:
    rows = {row.id: row for row in evidence}
    item = rows.get(request.evidenceId)
    if not item or not through or item.eventDate != through:
        return None
    for step in steps:
        if not supports_metric(step, item, rows, topic):
            continue
        sign, = direction_checks([item], {item.id})
        check = AgentMetricCheck(
            sourceTaskId=task_id, sourceEvidenceId=item.id, title=item.title, value=item.value, unit=item.unit,
            eventDate=item.eventDate, referenceValue=sign.referenceValue, test=request.test,
            tool=step.tool, arguments=step.arguments, methodKey="",
        )
        check.methodKey = _method(check, item, rows)
        return check
    return None


def _direction(value, reference):
    return (value > reference) - (value < reference)


def implies_forecast(text: str) -> bool:
    # A registered test asks whether the sign changed. Describing a move as
    # matching a registered direction turns that question into a forecast.
    earlier = r"(?:上次|前次|上轮|前一轮|上期)(?:的|登记的?|提出的|研究的)?"
    target = rf"(?:{earlier}|登记的?)?(?:检查|核查|复测|检验)方向"
    return bool(re.search(
        rf"{earlier}(?:预期|预测|预计|预判|判断)"
        rf"|(?:符合|吻合|印证|验证了|命中){target}"
        rf"|与{target}(?:一致|相符|吻合|相反|不符)",
        re.sub(r"\s+", "", text),
    ))


def retest_issue(reading: Reading, tracking: AgentTracking, metric: dict) -> str | None:
    """Check the new draft against the registered test using its per-request evidence aliases."""
    ref = metric.get("ref")
    if not ref:
        return None
    claims = [claim for claim in reading.summary if ref in claim.evidenceIds]
    if not claims:
        return "本轮已有可比收盘价，请在摘要中引用本次已复测的 metricCheck.ref。"
    for text in (reading.headline, *(claim.text for claim in claims)):
        if implies_forecast(text):
            return "指标复测是核查问题。请直接回答实际方向是否改变，不把上次核查问题写成事先作出的判断或预测。"
    if tracking.verdict not in ("supported", "challenged"):
        return None
    if (tracking.verdict == "supported") != metric["matchesTest"]:
        return ("请对照 metricCheck.matchesTest 核对登记的检验方向。符合才可标为 supported，"
                "不符合才可标为 challenged。注意检验的是延续还是改变，依据不足用 inconclusive。")
    required = {metric[key] for key in ("ref", "earlierCloseRef", "currentCloseRef") if metric.get(key)}
    if not any(required.issubset(claim.evidenceIds) for claim in claims):
        return ("确认或挑战前次判断时，同一条摘要须引用 metricCheck 中提供的复测及前后收盘编号"
                f"（{'、'.join(sorted(required))}）。不要用旧报道代替收盘价。")
    return None


def observe(check: AgentMetricCheck, through: date | None, topic: str,
            evidence: list[EvidenceItem], steps: list[AgentTaskStep]) -> AgentMetricCheck:
    """Measure signs against the original reference, never against yesterday's raw value."""
    result = check.model_copy(update={"status": "pending", "observedEvidenceId": None,
                                      "observedDate": None, "observedValue": None})
    if not through or through <= check.eventDate:
        return result
    step = next((row for row in steps if row.requestedBy == "system" and row.tool == check.tool
                 and row.arguments == check.arguments), None)
    if not step or step.status != "ok":
        result.status = "unavailable"
        return result
    rows = {row.id: row for row in evidence}
    candidates = [rows[ref] for ref in step.evidenceIds if rows[ref].eventDate == through
                  and supports_metric(step, rows[ref], rows, topic) and _method(check, rows[ref], rows) == check.methodKey]
    if len(candidates) != 1:
        result.status = "incomparable"
        return result
    current, = candidates
    unchanged = _direction(check.value, check.referenceValue) == _direction(current.value, check.referenceValue)
    result.status = "continued" if unchanged else "changed"
    result.observedDate = current.eventDate
    result.observedValue = current.value
    result.observedEvidenceId = current.id
    return result


def valid_retests(task: AgentTaskResult, rows: dict[str, EvidenceItem], cited: set[str]) -> bool:
    planned = task.tracking.retest
    if not task.metricChecks:
        return not planned
    origin = task.origin
    through = latest_close([rows[ref] for ref in origin.evidenceIds])
    own = [check for check in task.metricChecks if check.sourceTaskId == task.id]
    previous = [check for check in task.metricChecks if check.sourceTaskId != task.id]
    if (len(previous) > 1 or previous and not origin.previousTaskId
            or sum(check.status == "pending" for check in task.metricChecks) > 1):
        return False
    if planned:
        if (task.tracking.condition or planned.evidenceId not in task.reading.nextChecks[0].evidenceIds
                or planned.evidenceId not in cited or task.tracking.watch not in ("any", "price")):
            return False
        if own != [schedule_retest(task.id, origin.topic, planned, through, task.evidence, task.steps)]:
            return False
    elif own:
        return False
    for check in previous:
        if check.observedEvidenceId and check.observedEvidenceId not in cited:
            return False
        if observe(check, through, origin.topic, task.evidence, task.steps) != check:
            return False
    return True


def eligible(topic: str, through: date | None, evidence: list[EvidenceItem],
             steps: list[AgentTaskStep]) -> list[str]:
    if not through:
        return []
    rows = {item.id: item for item in evidence}
    # Do not offer a sign test whose next result is already forced by the
    # overlapping part of the window. Preserve previously registered tests.
    return [item.id for item in evidence if item.calculation and item.eventDate == through
            and not ((bound := drawdown_bounds(item, rows)) and bound.negative_next)
            and any(supports_metric(step, item, rows, topic) for step in steps)]
