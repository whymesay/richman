"""Bind a published investigation to the requests, tools and time bounds actually in its archive."""

from statistics import fmean

from .market import VOLUME_PERIOD
from .research_agent_calculations import (
    DRAWDOWN_CHANGE, DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA, RETURN_FORMULA, SPREAD_FORMULA,
    VOLATILITY_CHANGE, VOLATILITY_FORMULA, VOLUME_FORMULA,
)
from .research_agent_macro import MACRO_FORMULA
from .research_agent_retests import supports_metric
from .research_agent_source_check import external_rows
from .research_filing_comparison import FILING_FORMULA
from .research_models import AgentModelCall, AgentTaskResult, AgentTaskStep, EvidenceItem


def comparison_refs(rows: list[EvidenceItem], existing: set[str]) -> set[str]:
    """Inputs to a calculation cannot stand in for the calculated comparison."""
    calculations = {item.id for item in rows if item.calculation}
    inputs = {ref for item in rows if item.calculation
              for ref in item.calculation.inputEvidenceIds if ref not in calculations}
    return {row.id for row in rows} - existing - inputs


def _window(step: AgentTaskStep, rows: dict[str, EvidenceItem], topic: str) -> bool:
    items = [rows[ref] for ref in step.evidenceIds]
    if not items or not isinstance(step.output, dict) or not supports_metric(step, items[0], rows, topic):
        return False
    data = step.output
    formulas = [row.calculation.formula for row in items if row.calculation]
    if step.tool == "volume_window":
        return (formulas == [VOLUME_FORMULA] and step.evidenceIds[1:] == items[0].calculation.inputEvidenceIds
                and data == {"sessions": VOLUME_PERIOD, "current": items[-1].value, "unit": items[-1].unit,
                             "baselineMean": fmean(row.value for row in items[1:-1])})
    n = step.arguments["sessions"]
    if step.tool == "risk_window":
        risk = [DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA, VOLATILITY_FORMULA]
        compare = step.arguments.get("comparison") == "previous"
        expected = risk + [DRAWDOWN_CHANGE, VOLATILITY_CHANGE] + risk if compare else risk
        prices = items[len(expected):]
        if (formulas != expected or len(prices) != (2 if compare else 1) * n + 1
                or any(row.kind != "price" for row in prices)):
            return False
        inputs = [row.id for row in prices]
        if any(row.calculation.inputEvidenceIds != inputs[-n - 1:] for row in items[:3]):
            return False
        dates = {"sessions": n, "start": str(prices[-n - 1].eventDate), "end": str(prices[-1].eventDate)}
        if compare:
            if any(row.calculation.inputEvidenceIds != inputs[:n + 1] for row in items[5:8]):
                return False
            dates.update(previousStart=str(prices[0].eventDate), previousEnd=dates["start"])
        return data == dates

    relative = step.tool == "relative_window"
    expected = [SPREAD_FORMULA, RETURN_FORMULA, RETURN_FORMULA] if relative else [RETURN_FORMULA]
    if formulas != expected or len(items) != (7 if relative else 3):
        return False
    own = items[1] if relative else items[0]
    start, end = own.calculation.inputEvidenceIds
    dates = {"sessions": n, "start": str(rows[start].eventDate), "end": str(rows[end].eventDate)}
    ordered = [own.id, start, end]
    if relative:
        dates["benchmark"] = step.arguments["benchmark"]
        peer = rows[items[0].calculation.inputEvidenceIds[1]]
        ordered = [items[0].id, *ordered, peer.id, *peer.calculation.inputEvidenceIds]
    return step.evidenceIds == ordered and data == dates


def _rounds(task: AgentTaskResult, calls: list[AgentModelCall]) -> bool:
    """Replay state changes, including a challenge that requested more evidence."""
    reviews = {review.round: review.outcome for review in task.reviews}
    if len(reviews) != len(task.reviews) or list(reviews) != sorted(reviews):
        return False
    queried = {step.round for step in task.steps if step.requestedBy == "model"}
    draft = False
    for number, call in enumerate(calls, 1):
        if call.round != number or call.phase != ("challenge" if draft else "analysis"):
            return False
        outcome = reviews.get(number)
        if call.outcome == "final":
            if draft:
                return number == task.rounds == len(calls) and outcome == "verified"
            if outcome != "draft":
                return False
            draft = True
        elif call.outcome == "tools" and number in queried:
            if outcome:
                return False
            draft = False
        elif call.outcome not in ("invalid", "error", "tools") or outcome != "revise":
            return False
    return False


def _other_tool(step: AgentTaskStep, task: AgentTaskResult, items: list[EvidenceItem]) -> bool:
    """Reject substitutions between raw lookups and calculated observations."""
    args, data = step.arguments, step.output
    if not isinstance(data, dict):
        return False
    if step.tool == "quote_change":
        return data == {"observations": 2}  # Quote identity and order are checked with the underlying pair.
    if step.tool == "macro_revision":
        return True  # valid_revisions regenerates the complete record.
    if step.tool == "macro_window":
        return bool(items and items[0].calculation and items[0].calculation.formula == MACRO_FORMULA
                    and set(args) == {"observations"} and type(args["observations"]) is int
                    and args["observations"] in (1, 3, 6, 12, 24, 60))
    if step.tool == "filing_comparison":
        return bool(not args and items and items[0].calculation and items[0].calculation.formula == FILING_FORMULA)
    if step.tool == "event_window":
        return not args and step.requestedBy == "system"  # valid_windows checks the exact sample.
    if any(item.calculation for item in items):
        return False
    if step.tool == "previous_observations":
        return not args and len(items) <= 5 and data == {"observations": len(items)}
    if step.tool != "compare_report" or set(args) != {"kind", "limit"}:
        return False
    kinds = {"market": ("price", "probability", "derivative"), "macro": ("macro",),
             "disclosures": ("news", "fundamental"), "related": ("price", "probability", "derivative", "macro",
                                                                "news", "fundamental")}
    at = task.origin.reportAsOf or task.origin.asOf
    return (type(args["limit"]) is int and max(1, len(items)) <= args["limit"] <= 24
            and args["kind"] in kinds and all(item.kind in kinds[args["kind"]] for item in items)
            and data == {"asOf": at.isoformat(), "count": len(items)})


def valid_trace(task: AgentTaskResult, rows: dict[str, EvidenceItem], cited: set[str]) -> bool:
    """Prior failed attempts can have receipts, but only the last attempt produced these steps."""
    origin = task.origin
    if not task.modelCalls or task.toolCalls != len(task.steps) or not task.steps or not origin:
        return False
    last = task.modelCalls[-1]
    calls = [call for call in task.modelCalls if call.attempt == last.attempt]
    if (last.round != task.rounds or not task.reviews or task.reviews[-1].round != last.round
            or not _rounds(task, calls)):
        return False
    try:
        external = external_rows(task, rows)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False
    for item in rows.values():
        cutoff = origin.asOf if item.kind == "news" else origin.reportAsOf or origin.asOf
        if (item.eventDate and item.eventDate > cutoff.date()
                or item.observedAt and item.observedAt > cutoff and item.id not in external
                or item.publishedAt and item.publishedAt > cutoff):
            return False

    additions, produced = set(), set()
    existing = set(origin.evidenceIds)
    previous_round = 0
    for step in task.steps:
        if (step.round < previous_round or step.round > last.round or step.requestedBy == "model" and calls[step.round - 1].outcome != "tools"
                or step.requestedBy == "system" and step.round != 1):
            return False
        previous_round = step.round
        if step.status == "error":
            if step.evidenceIds:
                return False
            continue
        ids = set(step.evidenceIds)
        if len(ids) != len(step.evidenceIds) or not ids <= rows.keys() or step.error:
            return False
        items = [rows[ref] for ref in step.evidenceIds]
        if any(row.calculation and not set(row.calculation.inputEvidenceIds) <= ids for row in items):
            return False
        if step.tool in ("verify_source", "search_sources"):
            continue  # Rechecking the trigger does not satisfy the comparison requirement.
        if step.tool != "external_window" and ids.intersection(external):
            return False
        if step.tool in ("price_window", "relative_window", "volume_window", "risk_window"):
            if not _window(step, rows, origin.topic):
                return False
        elif step.tool != "external_window" and not _other_tool(step, task, items):
            return False
        additions.update(comparison_refs(items, existing))
        produced.update(ids)
        existing.update(ids)
    # The direction condition itself is supplied by the host before tools run.
    # It cannot replace a newly acquired comparison or its supporting steps.
    if task.comparison and task.comparison.deltaId:
        produced.add(task.comparison.deltaId)
    return bool(additions.intersection(cited) and all(not row.calculation or row.id in produced for row in rows.values()))
