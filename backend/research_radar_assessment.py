"""Compare the initial thesis with subsequent checks without another inference."""

from typing import Literal

from pydantic import BaseModel

from .models import UtcDatetime


class AssessmentSummary(BaseModel):
    status: Literal["challenged", "conflict", "supported", "pending"]
    supporting: int
    challenging: int
    undecided: int
    updatedAt: UtcDatetime
    headline: str
    evidence: str
    nextCheck: str


def assess(event, now):
    """Report competing tests explicitly. A count is not a probability or vote."""
    entries = []
    for check in event.checks:
        # A near-term price reversal and a longer-term trend can point in
        # opposite directions. Report each horizon separately in the tracker.
        if check.kind in ("macroRates", "macroMonth", "macroQuarter", "noticeMarket", "noticeFiling"):
            continue
        # Index returns and partial TIC windows only provide context.
        if check.kind in ("muCollection", "chips1", "chips5", "chipRates5", "chipStrength2") or check.kind.startswith(("rotationMonth", "repeatDemand", "treasuryMonth", "treasuryQuarter")):
            continue
        if check.recordedAt <= now and check.through <= now:
            entries.append((check.outcome, check.recordedAt, check.title, check.text))
    answer = event.result
    # A sensitivity run may support a concern about an opportunity. Its verdict
    # cannot be counted as a second independent vote for the original thesis.
    if answer and answer.agent and answer.createdAt <= now and answer.agent.recoveredTopic != "muCash":
        trace = answer.agent
        outcome = {"supports": "support", "challenges": "challenge", "unresolved": "mixed"}[trace.verdict]
        entries.append((outcome, answer.createdAt, "跨来源研判", trace.comparison.text))
    if not entries:
        return None
    supports = sum(e[0] == "support" for e in entries)
    challenges = sum(e[0] == "challenge" for e in entries)
    if challenges:
        status = "conflict" if supports else "challenged"
    else:
        status = "supported" if supports else "pending"
    # Surface the most recent contradiction even if another test later agreed.
    # Older observations remain individually dated in the event's evidence panel.
    first = max(entries, key=lambda e: (e[0] == "challenge", e[1]))
    next_check = event.lead.invalidation if challenges else (
        answer.reading.nextCheck.text if answer and answer.createdAt <= now else event.lead.horizon
    )
    return AssessmentSummary(
        status=status, supporting=supports, challenging=challenges, undecided=len(entries)-supports-challenges,
        updatedAt=first[1], headline=first[2], evidence=first[3], nextCheck=next_check,
    )
