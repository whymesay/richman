"""Post-disclosure observation dates and checks over frozen, completed daily bars."""

from datetime import date, datetime, timedelta
from functools import lru_cache
from math import isclose

from .research_analysis import news_available_at
from .research_metrics import prediction_window
from .research_models import AgentEventWindow, AgentTaskResult, EvidenceItem


@lru_cache(maxsize=2048)
def _dates(asset: str, available: datetime, sessions: int) -> tuple[date, date] | None:
    try:
        # Same convention as event_study. Start at the first full session's
        # close, then measure N additional close-to-close intervals.
        window = prediction_window(asset, available, sessions + 1, legacy=True)
        return window.firstDate, window.endDate
    except (ValueError, OverflowError, IndexError):
        return None


def _disclosure(item: EvidenceItem) -> bool:
    material = item.material
    return bool(item.kind == "news" and item.nature != "rumor" and (
        item.filing or material and material.has_original_detail and (
            material.financials or material.outlook or material.accession or item.nature == "official"
        )
    ))


def _new_windows(task: AgentTaskResult) -> list[AgentEventWindow]:
    origin = task.origin
    if not origin or not task.reading or origin.topic not in origin.instruments:
        return []
    cited = {ref for claim in [*task.reading.summary, *task.reading.risks] for ref in claim.evidenceIds}
    new = set(origin.newEvidenceIds or origin.evidenceIds)
    for item in task.evidence:
        if (item.id not in new or item.id not in cited or not _disclosure(item)
                or origin.topic not in item.instruments or not item.observedAt
                or not (published := news_available_at(item))):
            continue
        # A late local capture cannot retrospectively initiate a study at the
        # publisher's earlier timestamp. Treat the whole report as one vintage.
        available = max(published, item.observedAt, origin.asOf)
        if available != origin.asOf:
            continue
        asset = "crypto" if origin.topic.startswith("CRYPTO:") else "equity"
        windows = []
        for sessions in (1, 5):
            if dates := _dates(asset, available, sessions):
                windows.append(AgentEventWindow(
                    sourceTaskId=task.id, sourceEvidenceId=item.id, title=item.title, availableAt=available,
                    entryDate=dates[0], endDate=dates[1], sessions=sessions,
                ))
        return windows
    return []


def outstanding_event(event: AgentEventWindow, at: datetime) -> bool:
    # Retry gaps on later reports while the original window is still recent.
    return event.status == "pending" or event.status == "missing" and at.date() - event.endDate <= timedelta(days=30)


def schedule(task: AgentTaskResult) -> None:
    # Do not count several headlines or filings from the same session as
    # independent samples. Keep the first decision and its source reference.
    known = {(row.entryDate, row.sessions) for row in task.eventWindows}
    task.eventWindows.extend(row for row in _new_windows(task) if (row.entryDate, row.sessions) not in known)


def _return_value(series: EvidenceItem, event: AgentEventWindow, evidence: dict[str, EvidenceItem]) -> bool:
    trace = series.calculation
    if (not trace or series.kind != "calculation" or series.unit != "%" or series.value is None
            or len(trace.inputEvidenceIds) != 2 or series.eventDate != event.endDate):
        return False
    start, end = (evidence[ref] for ref in trace.inputEvidenceIds)
    return bool(start.kind == end.kind == "price" and start.source == end.source == series.source
                and start.instruments == end.instruments == series.instruments and start.unit == end.unit
                and start.eventDate == event.entryDate and end.eventDate == event.endDate
                and start.value and start.value > 0 and end.value and end.value > 0
                and isclose(series.value, (end.value / start.value - 1) * 100, rel_tol=1e-12, abs_tol=1e-12))


def valid_windows(task: AgentTaskResult, evidence: dict[str, EvidenceItem]) -> bool:
    steps = [step for step in task.steps if step.tool == "event_window" and step.status == "ok"]
    observed = [event for event in task.eventWindows if event.status == "observed"]
    if observed:
        if len(steps) != 1 or steps[0].output != {"windows": len(observed)}:
            return False
        # Several announcement windows can share a closing price or benchmark.
        pending = [event.relativeEvidenceId or event.returnEvidenceId for event in observed]
        required = set()
        while pending:
            ref = pending.pop()
            if ref not in required:
                required.add(ref)
                if evidence[ref].calculation:
                    pending.extend(evidence[ref].calculation.inputEvidenceIds)
        if required != set(steps[0].evidenceIds):
            return False
    elif steps:
        return False
    origin = task.origin
    asset = "crypto" if origin.topic.startswith("CRYPTO:") else "equity"
    seen = set()
    cited = {ref for claim in [*task.reading.summary, *task.reading.risks] for ref in claim.evidenceIds}
    for event in task.eventWindows:
        key = (event.entryDate, event.sessions)
        if (key in seen or event.availableAt > origin.asOf
                or _dates(asset, event.availableAt, event.sessions) != (event.entryDate, event.endDate)):
            return False
        seen.add(key)
        if event.sourceTaskId == task.id and event not in _new_windows(task):
            return False
        if event.status != "observed":
            if event.returnEvidenceId or event.relativeEvidenceId:
                return False
            continue
        series = evidence.get(event.returnEvidenceId)
        if (not series or series.instruments != [origin.topic] or not _return_value(series, event, evidence)):
            return False
        if series.id not in cited and event.relativeEvidenceId not in cited:
            return False
        if event.relativeEvidenceId:
            diff = evidence.get(event.relativeEvidenceId)
            if (not diff or not diff.calculation or len(diff.calculation.inputEvidenceIds) != 2
                    or diff.value is None or diff.unit != "个百分点" or diff.eventDate != event.endDate
                    or diff.calculation.inputEvidenceIds[0] != series.id):
                return False
            peer = evidence[diff.calculation.inputEvidenceIds[1]]
            if (peer.instruments == series.instruments or not _return_value(peer, event, evidence)
                    or diff.instruments != series.instruments + peer.instruments
                    or not isclose(diff.value, series.value - peer.value, rel_tol=1e-12, abs_tol=1e-12)):
                return False
    return True
