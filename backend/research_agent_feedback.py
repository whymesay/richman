"""Bounded changes to the investigation method based on verified, closed observations."""

from dataclasses import dataclass, field
from datetime import date, datetime

from .research_agent_retests import input_sources
from .research_models import AgentFollowUp, AgentTaskResult, EvidenceItem


@dataclass
class Feedback:
    metrics: list[dict] = field(default_factory=list)
    reason: str = ""
    sessions: int | None = None


def review_history(verified: list[AgentFollowUp], sample: dict, close: EvidenceItem | None,
                   *, demo: bool, cutoff: datetime) -> Feedback:
    """Newest first. Never interpret a sign change as a failed forecast.

    Two consecutive misses or changes on one basis justify a second time
    horizon. A new comparable success clears the trigger. News does not vote.
    """
    feedback = Feedback()
    sequences = {}
    pairs = set()
    for row in verified:
        task: AgentTaskResult = sample[row.taskId][1]
        if task.origin.asOf > cutoff:
            continue
        rows = {item.id: item for item in task.evidence}
        item = rows[row.observedEvidenceId]
        sources = input_sources(item, rows)
        if not sources or any((source == "demo") != demo for _, source, _ in sources):
            continue
        if row.result in ("changed", "continued"):
            metric = next(check for check in task.metricChecks if check.observedEvidenceId == item.id)
            sessions = metric.arguments.get("sessions")
            basis = (metric.tool, tuple(sorted(metric.arguments.items())), item.calculation.formula,
                     metric.referenceValue, sources)
            start, end = metric.eventDate, metric.observedDate
            pair = (basis, start, end)
            if pair in pairs:
                continue
            pairs.add(pair)
            feedback.metrics.append({
                "tool": metric.tool, "arguments": metric.arguments, "metric": metric.title,
                "earlierDate": start.isoformat(), "observedDate": end.isoformat(),
                "earlierDirection": row.referenceDirection, "observedDirection": row.observedDirection,
                "referenceValue": metric.referenceValue, "result": row.result,
            })
            reason = "同口径指标连续两次改变方向"
        else:
            check = task.comparison
            before = rows[check.condition.evidenceId]
            if before.kind != "price":
                continue
            sessions = check.condition.sessions
            start, end = before.eventDate, rows[check.observedId].eventDate
            basis = ("condition", before.title, check.condition.direction, sessions, sources)
            reason = "同方向同期限的条件连续两次未满足"
        if (not close or not close.eventDate or not isinstance(end, date) or end >= close.eventDate
                or (tuple(close.instruments), close.source, close.unit or "") not in sources):
            continue
        sequence = sequences.setdefault(basis, [])
        sequence.append(row.result)
        if len(sequence) == 2 and sequence[0] == sequence[1] and row.result in ("missed", "changed"):
            if not feedback.sessions:
                feedback.reason = reason
                feedback.sessions = 5 if sessions and sessions >= 20 else 20
    return feedback
