"""Decompose changes across two archived macro releases without assuming first-release data."""

from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise
import re

from .research_analysis import MACRO_NAMES, key, macro_identity
from .research_models import AgentContrast, AgentTaskResult, CalculationTrace, EvidenceItem, Reading
from .research_sources import GDELT_MACRO_SOURCE, MacroPoint


MACRO_FORMULA = "末次观测值 − 起始观测值"
REVISION = "同一统计期的本版读数 − 旧版读数"
WITHIN = "本版最新读数 − 本版前一统计期读数"
ACROSS = "本版最新读数 − 前一统计期旧版读数"
REVISION_LABELS = {REVISION: "同一统计期修订", WITHIN: "同版相邻观测变化", ACROSS: "跨报告净变化"}

_OBSERVATIONS = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "十二": 12, "二十四": 24, "六十": 60}
_COUNT = r"(\d{1,2}|二十四|十二|六十|[一两二三四五六])"
_STREAK = re.compile(r"连续" + _COUNT + r"次(?:观测)?(?:均|都)?(走阔|收窄|上升|下降|回落|上涨|下跌|持平|扩大)")
_EXTREME = re.compile(_COUNT + r"次观测(?:的)?(?:窗口|区间)(?:中|内)?的?(?:最?[高低]点|最[高低]值)")
_TREND = re.compile(r"趋势(?:尚未逆转|未变|不变|依旧|仍在延续|已经确立|已确立|持续|延续)")
_STRICT_RECOVERY = re.compile(r"(?:是否|能否)(?:跌破|低于|超过|高于|突破)[^。]{0,42}(?:是否|能否)(?:已)?完全(?:抵消|收复)")


def macro_path_issue(reading: Reading, evidence: dict[str, EvidenceItem], topic: str) -> str | None:
    """An endpoint change cannot by itself support a streak, trend or extremum."""
    changes = [row for row in evidence.values() if row.calculation and row.calculation.formula == MACRO_FORMULA]
    if not changes:
        return None
    # Use one complete observation sequence, matching the exact stored
    # window identity. Older vintages in the same assignment are ineligible.
    points = []
    for row in changes:
        trace = row.calculation
        if len(trace.inputEvidenceIds) != 2:
            continue
        last, first = (evidence.get(ref) for ref in trace.inputEvidenceIds)
        if not last or not first or not last.eventDate or not first.eventDate:
            continue
        series = sorted((item for item in evidence.values()
                         if item.kind == "macro" and item.source == last.source and item.title == last.title
                         and item.observedAt == last.observedAt and item.eventDate and item.value is not None
                         and first.eventDate <= item.eventDate <= last.eventDate), key=lambda item: item.eventDate)
        if len(series) > len(points) and row.id == key("macro-window", topic, *(item.id for item in series)):
            points = series
    if not points:
        return None
    summary = {ref for item in reading.summary for ref in item.evidenceIds}
    claims = [(reading.headline, summary)]
    claims.extend((item.text, set(item.evidenceIds)) for item in [*reading.summary, *reading.risks, *reading.nextChecks])
    for text, refs in claims:
        raw = set(refs)
        for row in changes:
            if row.id in refs:
                raw.update(row.calculation.inputEvidenceIds)
        text = re.sub(r"\s+", "", text)
        if _STRICT_RECOVERY.search(text) and not re.search(r"等于|达到|回到|持平", text):
            return "检验是否完全抵消变动要包括恰好回到起点。请写回到或越过该水平，另行区分是否突破。"
        for size in _EXTREME.findall(text):
            n = _OBSERVATIONS.get(size) or int(size)
            if len(points) <= n or any(item.id not in raw for item in points[-(n+1):]):
                return "窗口高低点需要引用完整的同版观测序列。也可直接选用已引用的确切观测值作下次核对基准。"
        for clause in re.split(r"[,，。！？;；]", text):
            if re.search(r"不能|不能够|无法|不足以|并非|不代表|若|是否|能否|未来|假设", clause):
                continue
            if _TREND.search(clause) and sum(item.id in raw for item in points) < 3:
                return "首尾两次观测只能说明净变化，不能证明趋势持续或已确立。请仅写明相隔次数与变化方向。"
            for match in _STREAK.finditer(clause):
                size, direction = match.groups()
                n = _OBSERVATIONS.get(size) or int(size)
                sign = 0 if direction == "持平" else 1 if direction in ("上升", "上涨", "走阔", "扩大") else -1
                historical = re.search(r"此前|曾经?|先前|一度", clause)
                ended = re.match(r"之?后", clause[match.end():]) or re.search(
                    r"结束|终结|中断|打破", clause[:match.start()]
                )
                if ended:
                    ends = [len(points) - 2]
                else:
                    ends = range(n, len(points)) if historical else [len(points) - 1]
                for end in ends:
                    samples = points[end - n:end + 1]
                    if len(samples) == n + 1 and all(p.id in raw for p in samples) and all(
                        (b.value > a.value) - (b.value < a.value) == sign for a, b in pairwise(samples)
                    ):
                        break
                else:
                    return "连续变化要逐次核对方向，并在同一条中引用每次观测和起点。只有首尾值时改写为相隔几次的净变化。"
    return None


def vintage(topic: str, item: EvidenceItem, cutoff: datetime, raw: str | None = None) -> date | None:
    """Old snapshots carry the query date only in their generated label. Require a complete identity match."""
    if (item.kind != "macro" or not item.eventDate or item.value is None or not item.unit or not item.detail
            or item.title != MACRO_NAMES.get(topic, item.title)
            or item.source not in (f"fred:{topic}", f"{GDELT_MACRO_SOURCE}{topic}")
            or item.observedAt and item.observedAt > cutoff):
        return None
    if raw is None:
        raw = item.detail[-11:-1]
    if not isinstance(raw, str):
        return None
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return None
    point = MacroPoint(date=item.eventDate, vintageDate=day, value=item.value)
    if (not item.eventDate <= day <= cutoff.date() or item.observedAt and day > item.observedAt.date()
            or (item.id, item.detail) != macro_identity(topic, point, item.source)):
        return None
    return day


def macro_change(topic: str, items: list[EvidenceItem]) -> EvidenceItem:
    anchor, count = items[-1], len(items) - 1
    before = items[0]
    inputs = [anchor.id, before.id]
    return EvidenceItem(
        id=key("macro-window", topic, *[item.id for item in items]),
        kind="calculation", source=anchor.source, eventDate=anchor.eventDate, observedAt=anchor.observedAt,
        title=f"{anchor.title} · 相隔 {count} 次观测的变化量", value=anchor.value - before.value,
        unit="个百分点" if anchor.unit == "%" else anchor.unit,
        detail=f"{before.eventDate} 至 {anchor.eventDate}，使用同一报告归档的序列。"
               "观测间隔可能不等，数值可能经修订，不能当作首次发布值或相对预期的差异。",
        calculation=CalculationTrace(formula=MACRO_FORMULA, inputEvidenceIds=inputs),
    )


def valid_macro(task: AgentTaskResult, row: EvidenceItem, inputs: list[EvidenceItem],
                 evidence: dict[str, EvidenceItem]) -> bool:
    if len(inputs) != 2:
        return False
    last, first = inputs
    if (not first.eventDate or not last.eventDate or last.id not in task.origin.evidenceIds
            or not last.unit or first.eventDate >= last.eventDate):
        return False
    steps = [step for step in task.steps if step.tool == "macro_window" and step.status == "ok"
             and step.evidenceIds and step.evidenceIds[0] == row.id]
    if not steps and task.status != "completed":
        # The tool can be checked in isolation before the task has a transcript.
        items = sorted((item for item in evidence.values()
                        if item.kind == "macro" and item.title == last.title and item.eventDate
                        and first.eventDate <= item.eventDate <= last.eventDate), key=lambda item: item.eventDate)
        vintages = None
    elif len(steps) == 1 and isinstance(steps[0].output, dict):
        step = steps[0]
        items = [evidence[ref] for ref in step.evidenceIds[1:]]
        count = len(items) - 1
        if (step.arguments.get("observations", 1) != count or step.output.get("observations") != count
                or step.output.get("series") != task.origin.topic or step.output.get("start") != str(first.eventDate)
                or step.output.get("end") != str(last.eventDate)):
            return False
        vintages = step.output.get("vintageDates")
        if vintages is not None and (not isinstance(vintages, list) or len(vintages) != len(items)
                                     or any(not isinstance(day, str) for day in vintages)):
            return False
    else:
        return False
    if len(items) - 1 not in (1, 3, 6, 12, 24, 60) or items[0] != first or items[-1] != last:
        return False
    for index, item in enumerate(items):
        if (item.kind != "macro" or item.source != last.source or item.title != last.title or item.unit != last.unit
                or item.value is None or not item.eventDate or not item.detail or item.observedAt != last.observedAt
                or index and items[index - 1].eventDate >= item.eventDate):
            return False
        raw = vintages[index] if vintages is not None else None
        if not vintage(task.origin.topic, item, task.origin.asOf, raw):
            return False
    return row == macro_change(task.origin.topic, items)


@dataclass(frozen=True)
class RevisionResult:
    data: dict
    evidence: list[EvidenceItem]


def revision_output(topic: str, cutoff: datetime, prior_report: str, old: EvidenceItem,
                    revised: EvidenceItem, current: EvidenceItem) -> RevisionResult | None:
    # Either the last observation itself was revised, or the next observation
    # arrived with a revised prior. Never splice different units or providers.
    same = current == revised
    points = [old, revised] if same else [old, revised, current]
    dates = [vintage(topic, item, cutoff) for item in points]
    if (not all(dates) or not prior_report or not old.observedAt or not revised.observedAt
            or not old.observedAt < revised.observedAt == current.observedAt
            or old.eventDate != revised.eventDate or old.value == revised.value
            or not same and revised.eventDate >= current.eventDate
            or dates[0] > dates[1] or dates[1] != dates[-1]
            or len({(item.source, item.unit, item.title) for item in points}) != 1):
        return None

    def difference(formula, after, before, note):
        refs = [after.id, before.id]
        return EvidenceItem(
            id=key("macro-revision", topic, prior_report, formula, *refs), kind="calculation",
            title=f"{current.title} · {REVISION_LABELS[formula]}", source=current.source,
            observedAt=current.observedAt, eventDate=after.eventDate, value=after.value - before.value,
            unit="个百分点" if current.unit == "%" else current.unit, detail=note,
            calculation=CalculationTrace(formula=formula, inputEvidenceIds=refs),
        )

    results = [difference(REVISION, revised, old,
                          f"{old.eventDate} 的两次归档读数。旧版未必是首次发布值，修订不代表新增统计期。")]
    if not same:
        results.extend((
            difference(WITHIN, current, revised, "两期均使用本次查询版本。只比较相邻观测，不推定发布间隔。"),
            difference(ACROSS, current, old, "跨报告净变化包含前值修订和同版相邻观测变化，不能解读为预期差。"),
        ))
    return RevisionResult(
        data={"previousReportId": prior_report, "samePeriod": same, "vintageDates": [str(day) for day in dates]},
        evidence=[*results, *points],
    )


def revision_contrast(items: list[EvidenceItem]) -> AgentContrast | None:
    changes = {row.calculation.formula: row for row in items if row.calculation and row.calculation.formula in (WITHIN, ACROSS)}
    if (within := changes.get(WITHIN)) and (net := changes.get(ACROSS)):
        if within.value > 0 > net.value or within.value < 0 < net.value:
            return AgentContrast(
                kind="macro_revision", evidenceIds=[within.id, net.id],
                detail="同版相邻观测变化与跨报告净变化方向相反。跨报告比较包含前一统计期的修订。",
            )
    return None


def valid_revisions(task: AgentTaskResult, evidence: dict[str, EvidenceItem]) -> bool:
    """Require all differences and their raw inputs to be replayable as one comparison."""
    measured = {item.id for item in evidence.values() if item.calculation and item.calculation.formula in REVISION_LABELS}
    steps = [step for step in task.steps if step.tool == "macro_revision"]
    if not measured and not steps:
        return True
    if len(steps) != 1 or not task.origin or not task.reading:
        return False
    step = steps[0]
    if (step.requestedBy != "system" or step.arguments or step.status != "ok"
            or len(step.evidenceIds) not in (3, 6) or not isinstance(step.output, dict)):
        return False
    prior = step.output.get("previousReportId")
    if not isinstance(prior, str) or prior == task.origin.reportId:
        return False
    records = [evidence[ref] for ref in step.evidenceIds]
    points = records[1:] if len(records) == 3 else records[3:]
    if points[-1].id not in task.origin.evidenceIds:
        return False
    expected = revision_output(task.origin.topic, task.origin.asOf, prior, points[0], points[1], points[-1])
    return bool(expected and expected.data == step.output and expected.evidence == records
                and measured == {item.id for item in records if item.calculation}
                and any(measured <= set(claim.evidenceIds) for claim in task.reading.summary))
