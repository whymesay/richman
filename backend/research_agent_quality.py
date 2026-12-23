"""Publication checks shared by the analyst and the separate challenge pass."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
import re
from typing import TYPE_CHECKING, Any

from pydantic import Field, ValidationError

from .research_agent_calculations import calculation_note, session_target
from .research_agent_corrections import archive_corrections
from .research_agent_macro import macro_path_issue
from .research_agent_methods import MethodChoice
from .research_agent_news import news_sessions, session_issue
from .research_agent_retests import implies_forecast
from .research_agent_text import QualityError, check_condition_text, check_content, risk_issue
from .research_agent_windows import window_issue, window_issues
from .research_evidence_table import evidence_rows as evidence_rows, without_links
from .research_filing_comparison import cites_filing
from .research_models import (
    AgentContrast, AgentDirection, AgentDirectionCheck, AgentOrigin, AgentTaskResult, AgentTracking, Claim, EvidenceItem,
    Input, Reading,
)

if TYPE_CHECKING:
    from .research_investigation import Investigation


DIRECTION_MISMATCH = "逐项核对未通过。检查每个 value 与 referenceValue 的大小关系，不能增删编号或改变比较基准。"
_FOREIGN_FRAGMENT = re.compile(r"[\u0400-\u052f\u0590-\u06ff\u0900-\u097f\u3040-\u30ff\uac00-\ud7af]{2,}")


class MeasurementError(QualityError):
    """A failed measurement interpretation may be recast as a checked quantitative plan."""


class DirectionAudit(Input):
    directions: dict[str, AgentDirection] = Field(min_length=1, max_length=120)
    counterexample: Claim | MethodChoice


def audited_reading(audit: DirectionAudit, draft: Reading, checks: list[AgentDirectionCheck],
                    refs: dict[str, str], choices: dict[str, dict[str, str]]) -> Reading:
    """Only an exact, independent set of comparisons may retain the draft."""
    expected = {refs[row.evidenceId]: row.direction for row in checks}
    if not expected or audit.directions != expected:
        raise QualityError(DIRECTION_MISMATCH)
    point = audit.counterexample
    if isinstance(point, MethodChoice):
        description = choices.get(point.ref, {}).get(point.limit)
        if not description:
            raise QualityError("请从 reviewLimits 中选择该指标适用且没有重复的局限代码。")
        point = Claim(text=description, evidenceIds=[point.ref])
    if not set(point.evidenceIds) <= expected.keys():
        raise QualityError("新增反例须引用本轮实际核对方向的指标编号。")
    if len(draft.risks) >= 5:
        raise QualityError("请按初稿结构提交完整修订，最多五条风险。")
    return draft.model_copy(update={"risks": [*draft.risks, point]})


def format_feedback(error: ValidationError) -> str:
    """Describe schema issues without echoing generated values or untrusted field names."""
    sections = ("summary", "risks", "nextChecks", "pendingJudgments")
    hints = []
    for issue in error.errors(include_url=False, include_context=False, include_input=False):
        location = issue["loc"]
        root = location[0] if location else None
        if root == "reading" and len(location) > 1 and location[1] in sections:
            section = location[1]
            if len(location) >= 4 and location[3] == "evidenceIds":
                hint = (f"reading.{section} 的每条 evidenceIds 需要一至十二个真实 E 编号。"
                        "引用计算结果即可，不必抄录所有逐日输入。")
            elif len(location) >= 4 and location[3] == "text":
                hint = f"reading.{section} 的每条 text 必须为非空字符串，最长 450 字。"
            else:
                hint = (f"reading.{section} 必须是对象数组，不能直接写字符串。"
                        '每项为 {"text":"一条定性判断","evidenceIds":["E编号"]}，用真实编号，最多五项。')
        elif root == "plan" and location[1:2] == ("observations",) and issue["type"] == "too_long":
            hint = ("plan.observations 最多四项，保留 planTemplate 提示的必选指标。"
                    "请勿把所有数据或底层输入逐一列入 observations。")
        elif root == "plan":
            hint = ("定量初稿请按 planTemplate 输出完整对象。observations 的键是指标编号，值是比较方向。"
                    "risk 和 follow 为对象。局限代码选择对应指标下的一个英文键。")
        elif root == "audit":
            hint = ("audit 仅含 directions 和 counterexample。directions 以全部待核对编号为键，"
                    "值为 higher、lower 或 unchanged。counterexample 按 auditTemplate 写成单个对象。")
        elif root == "tracking":
            hint = ("tracking 与 reading 同级，包含 verdict 和 watch。可选 condition 只能有 "
                    "evidenceId、direction 和可选整数 sessions。可选 retest 只能有 evidenceId 和 test，"
                    "与 condition 二选一，省略不确定的条件。")
        elif root == "toolCalls":
            hint = 'toolCalls 是含一至四项的数组，每项必须含字符串 id、工具名 name 和对象 arguments。'
        elif root == "reading":
            hint = "reading 仅含字符串 headline 和四个对象数组 summary、risks、nextChecks、pendingJudgments。"
        elif root == "limitations":
            hint = "limitations 为字符串数组，逐条写明资料局限，每条不超过 240 字。"
        elif issue["type"] == "extra_forbidden":
            hint = "移除示例结构之外的顶层字段。"
        else:
            hint = "返回一个无附加文字的 JSON 对象，action 只能为 tools、final 或 insufficient。"
        if hint not in hints:
            hints.append(hint)
        if len(hints) == 3:
            break
    return "返回结构无效。" + "".join(hints) + "请重新提交完整对象。"


def computed_readings(rows: list[dict], evidence: list[EvidenceItem], supplemental: set[str]) -> dict[str, str]:
    """Index calculated results separately from their often lengthy source rows."""
    return {
        row["ref"]: f"{row['title']}，{note}"
        for row, item in zip(rows, evidence, strict=True)
        if item.id in supplemental and (note := calculation_note(item))
    }


def reviewed_detail(task: AgentTaskResult) -> AgentTaskResult:
    if notes := archive_warnings(task):
        return task.model_copy(update={"archiveWarnings": list(notes.values()),
                                       "archiveCorrections": archive_corrections(task)})
    return task


def archive_warnings(task: AgentTaskResult) -> dict[str, str]:
    """Apply today's editorial checks separately from the immutable historical verdict."""
    if not task.origin or task.status != "completed" or not task.reading or task.evidenceNumbers:
        return {}
    reading, topic = task.reading, task.origin.topic
    rows = {item.id: item for item in task.evidence}
    warnings = {}
    if notices := [issue.notice() for issue in window_issues(reading, task.evidence, topic)]:
        warnings["price_window"] = " ".join(notices)
    if issue := risk_issue(reading, rows):
        warnings["risk_citation"] = (
            issue.replace("不能变浅", "无法变浅")
            if "不能变浅" in issue else "部分风险对比缺少对应变化量，请分别核对最大回撤和波动率。"
        )
    if macro_path_issue(reading, rows, topic):
        warnings["macro_path"] = "宏观变化路径需要复核。请区分连续变化与首尾净变化，并核对观测版本。"
    if session_issue(reading, news_sessions(task.origin, task.evidence)):
        warnings["news_session"] = "报道时间或交易时段需要复核。盘前期货与标的收盘价有不同口径。"
    repeated = {check.observedEvidenceId for check in task.metricChecks if check.observedEvidenceId}
    if repeated and (implies_forecast(reading.headline) or any(
        repeated.intersection(claim.evidenceIds) and implies_forecast(claim.text) for claim in reading.summary
    )):
        warnings["retest_wording"] = "上次登记的是指标复测问题。请核对两次读数，勿将方向延续或改变计为预测命中。"
    return warnings


def event_rows(investigation: Investigation, refs: dict[str, str]) -> list[dict[str, Any]]:
    return [without_links({
        **event.model_dump(mode="json", include={"availableAt", "entryDate", "endDate", "sessions", "status", "title"}),
        "returnRef": refs.get(event.returnEvidenceId), "relativeRef": refs.get(event.relativeEvidenceId),
    }) for event in investigation.events]


def _cited(items: Iterable[Claim]) -> set[str]:
    return {ref for item in items for ref in item.evidenceIds}


def _check_language(reading: Reading, by_id: dict[str, EvidenceItem]) -> None:
    """Ask for a clean Chinese rewrite if the model splices in untranslated words.

    A proper name or original term from a cited source may keep its own script.
    Never change the source text or an already archived reading.
    """
    for claim in [*reading.summary, *reading.risks, *reading.nextChecks, *reading.pendingJudgments, None]:
        text = claim.text if claim else reading.headline
        for word in _FOREIGN_FRAGMENT.findall(text):
            refs = claim.evidenceIds if claim else _cited(reading.summary)
            sources = [by_id[ref] for ref in refs]
            if not any(word in row.title or word in (row.detail or "") or row.material and any(
                    word in excerpt.text for excerpt in row.material.excerpts) for row in sources):
                raise QualityError("文字中混入了引用资料以外的外语片段，请用完整简体中文句子重写，保留标的代码。")


def _resolve(reading: Reading, evidence: list[EvidenceItem]) -> Reading:
    aliases = {f"E{i}": item.id for i, item in enumerate(evidence, 1)}
    sections = {}
    for part in ("summary", "risks", "nextChecks", "pendingJudgments"):
        claims = []
        for item in getattr(reading, part):
            if not set(item.evidenceIds) <= aliases.keys():
                raise QualityError("引用无效。仅使用本轮 evidence 中列出的 E 编号。")
            refs = [aliases[ref] for ref in dict.fromkeys(item.evidenceIds)]
            claims.append(item.model_copy(update={"evidenceIds": refs}))
        sections[part] = claims
    return reading.model_copy(update=sections)


def validate(
    reading: Reading, evidence: list[EvidenceItem], *, template: str | None, origin: AgentOrigin | None,
    investigation: Investigation | None, tracking: AgentTracking | None, supplemental: set[str],
    current_quotes: set[str], checks: Iterable[AgentContrast] = (),
) -> Reading:
    result = _resolve(reading, evidence)
    by_id = {item.id: item for item in evidence}
    if origin:
        _check_language(result, by_id)
    check_content(result, by_id, automatic=origin is not None)
    summary = _cited(result.summary)
    if template == "cross_asset":
        cited = [row for row in evidence if row.id in summary.intersection(current_quotes) and row.value is not None]
        classes = {"crypto" if asset.startswith("CRYPTO:") else "equity"
                   for row in cited if row.kind == "price" for asset in row.instruments}
        if classes != {"crypto", "equity"} or not any(row.kind == "probability" for row in cited):
            raise QualityError("跨资产结论须引用 currentQuoteRefs 内的股票及加密资产收盘价、合格的预测市场盘口。")
    if not origin or not investigation:
        return result
    if issue := window_issue(result, evidence, origin.topic):
        raise MeasurementError(issue)
    if issue := risk_issue(result, by_id):
        raise MeasurementError(issue)
    if issue := macro_path_issue(result, by_id, origin.topic):
        raise MeasurementError(issue)
    if issue := session_issue(result, news_sessions(origin, evidence)):
        raise QualityError(issue)
    focus = set(origin.focusEvidenceIds or origin.newEvidenceIds or origin.evidenceIds)
    if not summary.intersection(focus):
        raise QualityError("主要结论没有引用本次触发的新证据。")
    if not tracking or tracking.watch not in investigation.watches:
        raise QualityError("请给出 tracking.verdict 并从 allowedWatches 中选择 tracking.watch。")
    if bool(origin.previousTaskId) == (tracking.verdict == "initial"):
        raise QualityError("首次研究使用 initial，复核必须说明支持、挑战或尚无法判断。")
    if origin.recovery and not set(origin.recovery.evidenceIds).intersection(summary | _cited(result.risks)):
        raise QualityError("没有引用此次补齐的对照。请在结论或反例中引用 recoveredRefs。")
    cited = summary | _cited(result.risks)
    if investigation.revision_refs and not any(
        set(investigation.revision_refs) <= set(claim.evidenceIds) for claim in result.summary
    ):
        raise QualityError("请在同一条结论中引用 revisionRefs 内的全部修订与变化，区分同版比较和跨报告比较。")
    if investigation.quote_ref and investigation.quote_ref not in cited:
        raise QualityError("请在结论或风险中引用 quoteRef 核对的同一合约快照差额。")
    if investigation.volume_signal and investigation.volume_ref not in cited:
        raise QualityError("本期有放量信号，请在结论或风险中引用已复算的 volumeRef，不能推断资金流向。")
    if not cites_filing(investigation.filing_refs, result):
        raise QualityError("请调用 filing_comparison，按 filingChangeRefs 映射在同一条结论或风险中引用新财报及其差额。")
    if any(not set(check.evidenceIds) <= cited for check in checks):
        raise QualityError("复核须同时覆盖 crossChecks 中方向相反的两项数据，在结论或风险中引用每一组的两个 refs。")
    if any(event.status == "observed" and not {event.returnEvidenceId, event.relativeEvidenceId}.intersection(cited)
           for event in investigation.events):
        raise QualityError("每个已完成的公告观察期都须在结论或风险中引用 eventWindows 的 returnRef 或 relativeRef。")
    if not supplemental.intersection(summary | _cited(result.risks)):
        raise QualityError("需通过工具补充不同的对照观测，在结论或反例中引用。若无对照，返回 insufficient。")
    previous = {item.id for item in investigation.previous} - focus
    if origin.previousTaskId and tracking.verdict in ("supported", "challenged") and not any(
        previous.intersection(claim.evidenceIds) and focus.intersection(claim.evidenceIds) for claim in result.summary
    ):
        raise QualityError("改变或确认原判断须在同一条 summary 中引用前次与新增观测。若不可比，请标为 inconclusive。")
    return result


def resolve_tracking(tracking: AgentTracking, reading: Reading, investigation: Investigation,
                     evidence: list[EvidenceItem], now: datetime) -> AgentTracking:
    """Keep the same direction through gaps. A same-period revision updates only its baseline."""
    condition = tracking.condition
    check = investigation.comparison
    if check:
        check_condition_text(reading, check)
        if check.result in ("met", "missed"):
            pair = {check.condition.evidenceId, check.observedId}
            if not any(pair <= set(claim.evidenceIds) for claim in reading.summary):
                raise QualityError("核查结果须在同一条 summary 中引用 previous.comparison 的 anchor 和 observed。")
            if check.result == "missed" and tracking.verdict == "supported":
                raise QualityError("核查条件未满足，不能据此确认原判断。")
        elif tracking.verdict != "inconclusive":
            raise QualityError("原核查条件没有可比的新一期观测，请标记 inconclusive。")
        if check.result in ("pending", "revision", "incomparable", "unobserved"):
            ref = check.observedId if check.result == "revision" else check.condition.evidenceId
            anchor = next(item for item in evidence if item.id == ref)
            carried = check.condition.model_copy(update={"evidenceId": ref})
            return tracking.model_copy(update={"condition": carried, "watch": anchor.kind})
    if condition is None:
        return tracking
    anchors = {item.id for item in investigation.anchors}
    selected = next((item for i, item in enumerate(evidence, 1) if condition.evidenceId == f"E{i}"), None)
    if (not selected or selected.id not in anchors or selected.kind != tracking.watch
            or selected.id not in reading.nextChecks[0].evidenceIds):
        raise QualityError("核查基准须来自 testableRefs，与 watch 类型一致并在首个 nextChecks 中引用。")
    target = None
    if condition.sessions is not None:
        target = session_target(selected, condition.sessions, now)
        if target is None:
            raise QualityError("固定期限只支持 sessionTargets 列出的收盘价和未截止的交易日。")
    if condition.targetDate is not None and condition.targetDate != target:
        raise QualityError("不能指定核查日期。只选择 sessions，目标日由主机按交易日历确定。")
    pinned = condition.model_copy(update={"evidenceId": selected.id, "targetDate": target})
    return tracking.model_copy(update={"condition": pinned})
