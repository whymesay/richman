"""Read-only audit of topic continuity, registrations and realized feedback."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.research_agent_archive import read_agent_result
from backend.research_agent_events import outstanding_event
from backend.research_agent_followups import matches_registration, verified_follow_ups
from backend.research_agent_retests import outstanding_metric
from backend.research_store import ResearchStore


def _continuity(prior, task):
    if task.origin.previousTaskId != (prior.id if prior else None):
        yield "broken_predecessor"
    if not prior:
        return
    if prior.origin.asOf > task.origin.asOf:
        yield "out_of_order"
    if condition := prior.tracking.condition:
        check = task.comparison
        if not matches_registration(task, prior):
            yield "lost_condition"
        elif check.result not in ("met", "missed"):
            anchor = check.observedId if check.result == "revision" else check.condition.evidenceId
            if task.tracking.condition != condition.model_copy(update={"evidenceId": anchor}):
                yield "replaced_open_condition"
    if metric := outstanding_metric(prior):
        if not any(item.model_copy(update={"status": "pending", "observedDate": None, "observedValue": None,
                                           "observedEvidenceId": None}) == metric for item in task.metricChecks):
            yield "lost_metric"
    for event in prior.eventWindows:
        if outstanding_event(event, task.origin.asOf) and not any(
            item.model_copy(update={"status": event.status, "returnEvidenceId": None,
                                    "relativeEvidenceId": None}) == event for item in task.eventWindows
        ):
            yield "lost_event"


def audit_loop(store):
    if not store.read_only:
        raise ValueError("read_only_required")
    latest = {}
    totals, issues, topics = Counter(), Counter(), Counter()
    examples = {}
    sample = {}
    with store.connect() as db:
        db.execute("BEGIN")
        for seq, task_id, topic, report_id, raw in db.execute("""
            SELECT o.rowid,o.task_id,o.topic,o.report_id,CASE WHEN NOT t.isolated THEN t.data END
            FROM research_agent_origin o JOIN research_agent_task t ON t.id=o.task_id
            WHERE t.status='completed' ORDER BY o.rowid
        """):
            task = read_agent_result(raw, task_id, "completed", topic=topic, report_id=report_id)
            if not task:
                issues["invalid_archive"] += 1
                examples.setdefault("invalid_archive", task_id)
                continue
            for issue in _continuity(latest.get(topic), task):
                issues[issue] += 1
                examples.setdefault(issue, task_id)
            latest[topic] = task
            topics[topic] += 1
            totals["completed"] += 1
            origin = task.origin
            focus = set(origin.focusEvidenceIds or origin.newEvidenceIds or origin.evidenceIds)
            if any(item.kind == "news" and item.id in focus for item in task.evidence):
                totals["newsFocused"] += 1
            if task.tracking.condition and (not task.comparison or task.comparison.result in ("met", "missed")):
                totals["directionRegistrations"] += 1
            for metric in task.metricChecks:
                if metric.sourceTaskId == task.id:
                    totals["metricRegistrations"] += 1
                elif metric.status == "pending":
                    totals["metricCarryForwards"] += 1
            for event in task.eventWindows:
                if event.sourceTaskId == task.id:
                    totals["eventRegistrations"] += 1
                elif event.status == "observed":
                    totals["observedEvents"] += 1
            if (task.comparison and task.comparison.result in ("met", "missed")
                    or any(item.status in ("continued", "changed") for item in task.metricChecks)):
                sample[task_id] = (seq, task)
        checked, skipped = verified_follow_ups(db, dict(reversed(sample.items())))
        if skipped:
            issues["unverified_result"] += skipped
    open_checks = {}
    for topic, task in latest.items():
        metric = outstanding_metric(task)
        events = [item for item in task.eventWindows if outstanding_event(item, task.origin.asOf)]
        condition = task.tracking.condition
        open_checks[topic] = {
            "taskId": task.id, "watch": task.tracking.watch,
            "direction": condition.direction if condition else None,
            "targetDate": condition.targetDate.isoformat() if condition and condition.targetDate else None,
            "metric": ({"tool": metric.tool, "arguments": metric.arguments, "status": next(
                item.status for item in task.metricChecks if item.sourceTaskId == metric.sourceTaskId
            ), "sourceTaskId": metric.sourceTaskId} if metric else None),
            "eventDates": [item.endDate.isoformat() for item in events],
        }
    return {
        "counts": dict(totals), "topics": dict(topics.most_common()),
        "verifiedResults": dict(Counter(item.result for item in checked)),
        "latest": open_checks, "issues": dict(issues), "examples": examples,
    }


def main():
    parser = argparse.ArgumentParser(description="只读检查自主研究的跨任务登记、复盘结果与待跟踪主题。")
    parser.add_argument("--database", required=True, type=Path)
    args = parser.parse_args()
    store = ResearchStore(args.database, read_only=True)
    try:
        result = audit_loop(store)
    except (sqlite3.Error, ValueError):
        parser.error("无法读取指定的自主研究归档。")
    finally:
        store.close()
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(bool(result["issues"]) or not result["topics"])


if __name__ == "__main__":
    sys.exit(main())
