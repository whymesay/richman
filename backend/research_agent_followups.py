"""Reconcile a recent result with its earlier registration in the same SQLite snapshot."""

from sqlite3 import Connection

from .research_agent_archive import evidence_version, read_agent_result
from .research_analysis import key
from .research_models import AgentDirection, AgentFollowUp, AgentTaskResult


def _direction(value: float, reference: float = 0) -> AgentDirection:
    return "higher" if value > reference else "lower" if value < reference else "unchanged"


def matches_registration(task: AgentTaskResult, source: AgentTaskResult) -> bool:
    check, registered = task.comparison, source.tracking.condition
    if not check or not registered or registered.model_copy(update={"evidenceId": check.condition.evidenceId}) != check.condition:
        return False
    rows = {item.id: item for item in task.evidence}
    anchor = next(item for item in source.evidence if item.id == registered.evidenceId)
    before = rows[check.condition.evidenceId]
    return (before.id in (anchor.id, key("prior", source.id, evidence_version(anchor)))
            and anchor.model_copy(update={"id": before.id}) == before)


def _condition(task: AgentTaskResult, source: AgentTaskResult) -> tuple[tuple, AgentFollowUp]:
    check, registered = task.comparison, source.tracking.condition
    rows = {item.id: item for item in task.evidence}
    anchor = next(item for item in source.evidence if item.id == registered.evidenceId)
    before, after = rows[check.condition.evidenceId], rows[check.observedId]
    by_day = before.kind in ("macro", "price")
    pair = (task.origin.topic, before.kind, before.source, before.title, before.unit,
            before.eventDate if by_day else before.observedAt, after.eventDate if by_day else after.observedAt)
    return pair, AgentFollowUp(
        taskId=task.id, topic=task.origin.topic, asOf=task.origin.asOf, metric=before.title,
        sourceTaskId=source.id, sourceEvidenceId=anchor.id, observedEvidenceId=check.deltaId,
        referenceDirection=registered.direction, observedDirection=_direction(rows[check.deltaId].value),
        result=check.result,
    )


def verified_follow_ups(
    db: Connection, sample: dict[str, tuple[int, AgentTaskResult | None]],
) -> tuple[list[AgentFollowUp], int]:
    """Do not mix a direction condition with an observation of a metric's persistence.

    The sample is ordered by registration. A baseline can predate that sample.
    Trace carried conditions back to the originating registration in descending row order.
    """
    known = dict(sample)

    def registered(task_id: str | None, seq: int, current: AgentTaskResult) -> AgentTaskResult | None:
        if not task_id:
            return None
        if task_id not in known:
            row = db.execute("""
                SELECT o.rowid, o.topic, o.report_id, t.data
                FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
                WHERE o.task_id=? AND t.status='completed' AND t.isolated=0
            """, (task_id,)).fetchone()
            known[task_id] = (row[0], read_agent_result(
                row[3], task_id, "completed", topic=row[1], report_id=row[2],
            )) if row else (0, None)
        order, task = known[task_id]
        if (order < seq and task and task.status == "completed" and task.origin.topic == current.origin.topic
                and task.origin.asOf <= current.origin.asOf and task.createdAt <= current.createdAt):
            return task
        return None

    def original_condition(task: AgentTaskResult, source: AgentTaskResult) -> bool:
        # A carried copy alone cannot prove that the direction was registered.
        # Every hop must be older and keep the same horizon and baseline.
        while matches_registration(task, source):
            check, carried = source.comparison, source.tracking.condition
            if not check or check.result in ("met", "missed"):
                return carried.evidenceId in source.origin.evidenceIds
            anchor = check.observedId if check.result == "revision" else check.condition.evidenceId
            if carried != check.condition.model_copy(update={"evidenceId": anchor}):
                return False
            task = source
            source = registered(task.origin.previousTaskId, known[task.id][0], task)
            if not source:
                return False
        return False

    results = {}
    skipped = 0
    for order, task in sample.values():
        if not task or task.status != "completed":
            continue
        check = task.comparison
        if check and check.result in ("met", "missed") and not check.revisedInReportId:
            source = registered(task.origin.previousTaskId, order, task)
            if source and original_condition(task, source):
                pair, item = _condition(task, source)
                results.setdefault(pair, item)
            else:
                skipped += 1
        for metric in task.metricChecks:
            if metric.status not in ("continued", "changed"):
                continue
            source = registered(metric.sourceTaskId, order, task)
            # The current task independently recalculated the new reading.
            # Match every original field, including the threshold and method.
            baseline = metric.model_copy(update={
                "status": "pending", "observedValue": None, "observedDate": None, "observedEvidenceId": None,
            })
            if not source or baseline not in source.metricChecks:
                skipped += 1
                continue
            pair = ("retest", source.id, metric.sourceEvidenceId)
            results.setdefault(pair, AgentFollowUp(
                taskId=task.id, topic=task.origin.topic, asOf=task.origin.asOf, metric=metric.title,
                sourceTaskId=source.id, sourceEvidenceId=metric.sourceEvidenceId,
                observedEvidenceId=metric.observedEvidenceId, result=metric.status, referenceValue=metric.referenceValue,
                referenceDirection=_direction(metric.value, metric.referenceValue),
                observedDirection=_direction(metric.observedValue, metric.referenceValue),
            ))
    return list(results.values()), skipped
