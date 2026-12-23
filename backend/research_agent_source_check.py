"""Verify the separate post-report data vintage without changing the trigger snapshot."""

from datetime import date
import re
from typing import Annotated

from pydantic import Field, FiniteFloat

from .research_agent_calculations import interval_return, session_target
from .crypto import VENDORS_BY_QUOTE
from .market_vendors import EQUITY_VENDORS
from .research_agent_feeds import MACRO_FEEDS
from .research_agent_web_data import decision, valid_search
from .research_analysis import key
from .research_models import AgentSourceCheck, AgentTaskResult, EvidenceItem, Input


def tolerance(topic: str, value: float) -> float:
    if topic.startswith("CRYPTO:"):
        return abs(value) * .005
    if ":" in topic:
        return max(.01, abs(value) * .0001)
    return {"CPIAUCSL": .0005, "DTWEXBGS": .00005}.get(topic, .005)


def differences(topic, closes, reference):
    return [day for day, value in closes if day in reference
            and abs(value - reference[day]) > tolerance(topic, reference[day])]


class SourcePacket(Input):
    check: AgentSourceCheck
    closes: list[tuple[date, Annotated[FiniteFloat, Field(gt=0)]]] = Field(default_factory=list, max_length=61)
    reference: dict[date, Annotated[FiniteFloat, Field(gt=0)]] = Field(default_factory=dict, max_length=61)

    def version(self):
        return key("external-check-v1", self.model_dump_json())

    def validate_for(self, anchor: EvidenceItem, topic: str, report_id: str):
        check = self.check
        if (check.reportId != report_id or check.topic != topic or anchor.eventDate != check.sessionDate
                or (anchor.value, anchor.unit, anchor.source) != (check.primaryValue, check.unit, check.primary)
                or check.tolerance != tolerance(topic, anchor.value) or check.sessions != len(self.closes)
                or check.primary in check.attempted or len(set(check.attempted)) != len(check.attempted)):
            return False
        if (len(self.reference) != check.comparedSessions or self.reference.keys() - dict(self.closes).keys()
                or check.divergentDates != differences(topic, self.closes, self.reference)
                or self.reference.get(check.sessionDate, anchor.value) != anchor.value):
            return False
        web = None
        if check.search:
            from .research_agent_discovery import query_for
            if (check.checkedAt < check.search.searchedAt or check.search.strategy != "datasets"
                    or check.search.query != query_for(check, "datasets") or not valid_search(check.search, check)):
                return False
            web = decision(check.search)
        if check.state in ("unavailable", "unsupported"):
            return (not web and not self.closes and check.alternate is None and check.alternateValue is None
                    and check.reason is not None and (check.state == "unsupported") == (check.reason == "unsupported")
                    and bool(check.attempted) == (check.state == "unavailable"))
        if (not check.attempted or check.alternate != check.attempted[-1] or check.alternateValue is None or check.reason is not None
                or (abs(anchor.value - check.alternateValue) <= check.tolerance) != (check.state == "matched")):
            return False
        if check.alternate.startswith("web:"):
            from .research_agent_discovery import selected_source
            return bool(web and check.alternate == selected_source(web) and check.state == web.result
                        and web.value == check.alternateValue and not self.closes
                        and (anchor.kind == "macro" or anchor.kind == "price" and anchor.instruments == [topic]))
        if check.state == "matched" and web and web.result == "conflict":
            return False
        if anchor.kind == "macro":
            return not self.closes and check.alternate == MACRO_FEEDS.get(topic)
        if topic.startswith("CRYPTO:"):
            allowed = (*VENDORS_BY_QUOTE.get(check.unit, ()), *(("kraken",) if check.unit == "USD" else ()))
        else:
            allowed = (*EQUITY_VENDORS, "nasdaq")
        if (check.alternate not in allowed or check.primary == check.alternate or anchor.kind != "price"
                or anchor.instruments != [topic] or not self.closes
                or self.closes[-1] != (anchor.eventDate, check.alternateValue)):
            return False
        return all(session_target(self.price(i), 1) == day for i, (day, _) in enumerate(self.closes[1:]))

    def price(self, index: int) -> EvidenceItem:
        day, value = self.closes[index]
        check = self.check
        symbol = check.topic.partition(":")[2].replace("-", "/") if check.topic.startswith("CRYPTO:") else check.topic.partition(":")[2]
        return EvidenceItem(id=key("window-price", check.topic, check.alternate, day, value), kind="price",
                            source=check.alternate, title=f"{symbol} 收盘价 · {day}", instruments=[check.topic],
                            observedAt=check.checkedAt, eventDate=day, value=value, unit=check.unit,
                            detail="外部补采的历史收盘，采集时间单列。可能含后续修订。")

    def window_data(self, series):
        return {"start": str(series[1].eventDate), "end": str(series[2].eventDate),
                "source": self.check.alternate, "version": self.version()}

    def window(self, sessions: int) -> list[EvidenceItem]:
        if (self.check.state != "matched" or type(sessions) is not int or sessions not in (1, 5, 20, 60)
                or len(self.closes) <= sessions):
            return []
        start, end = self.price(-sessions - 1), self.price(-1)
        if any(day >= start.eventDate for day in self.check.divergentDates):
            return []
        return [interval_return(start, end, sessions), start, end]


def unsupported_claim(reading, check):
    if not reading:
        return False
    parts = [reading.headline, *(row.text for row in (*reading.summary, *reading.risks, *reading.nextChecks,
                                                      *reading.pendingJudgments))]
    claim = r"(?<![未不无])(?:已获|经过|通过|得到|已有|已由|已完成|经由|经)(?:多个|多家|两个|两家|双|多)(?:独立)?(?:信源|数据源|来源|渠道)(?:交叉|相互)?(?:证实|印证|验证|确认|核实)"
    if check.state != "matched" and any(re.search(claim, part) for part in parts):
        return True
    return any(re.search(r"(?:两家|多个|多家|两条|两个|双|多)独立(?:信源|数据源|来源|渠道)(?:交叉|相互)?(?:证实|印证|验证|确认|核实)", part)
               for part in parts)


def task_packet(task: AgentTaskResult) -> SourcePacket | None:
    """Only a host-recorded, version-bound comparison can admit later retrieval times."""
    steps = [s for s in task.steps if s.tool == "verify_source" and s.status == "ok"]
    if not steps:
        return None
    step, = steps
    anchor_id, = step.evidenceIds
    anchor = next((item for item in task.evidence if item.id == anchor_id), None)
    packet = SourcePacket.model_validate(step.output["packet"])
    check = packet.check
    origin = task.origin
    first = next(call for call in task.modelCalls if call.attempt == task.modelCalls[-1].attempt)
    if (task.steps[0] != step or step.round != 1 or step.requestedBy != "system" or step.arguments or not anchor
            or anchor_id not in origin.evidenceIds or check.state == "conflict" or unsupported_claim(task.reading, check)
            or check.search and check.search.searchedAt < (origin.reportAsOf or origin.asOf)
            or not (origin.reportAsOf or origin.asOf) <= check.checkedAt <= first.startedAt
            or not packet.validate_for(anchor, origin.topic, origin.reportId)
            or step.output != {"packet": packet.model_dump(mode="json"), "version": packet.version()}):
        raise ValueError("invalid_external_verification")
    return packet


def external_rows(task, rows):
    packet = task_packet(task)
    external = set()
    for step in task.steps:
        if step.tool == "search_sources" and step.status == "ok":
            from .research_agent_discovery import validate_step
            if not packet or not validate_step(step, packet.check, task):
                raise ValueError("invalid_search_step")
        if step.tool != "external_window" or step.status != "ok":
            continue
        if not packet or set(step.arguments) != {"sessions"}:
            raise ValueError("missing_external_capture")
        series = packet.window(step.arguments["sessions"])
        if (not series or step.evidenceIds != [item.id for item in series]
                or any(rows[item.id] != item for item in series)
                or step.output != packet.window_data(series)):
            raise ValueError("invalid_external_window")
        external.update(step.evidenceIds)
    return external
