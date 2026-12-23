"""Constrained authoring for a failed quantitative draft, before a full challenge.

No generated facts are repaired in place. The model must resubmit its own
citations and signed comparisons, select a relevant limitation, and choose
a falsifiable follow-up. Reject the entire selection on any mismatch.
"""

from typing import Literal

from pydantic import Field

from .market import VOLUME_PERIOD
from .research_agent_calculations import (
    DRAWDOWN_CHANGE, DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA, MACRO_FORMULA, OBSERVATION_FORMULA,
    RETURN_FORMULA, SPREAD_FORMULA, VOLATILITY_CHANGE, VOLUME_FORMULA, direction_checks,
)
from .research_agent_macro import REVISION_LABELS
from .research_agent_methods import ALLOWED, LIMITS
from .research_agent_text import QualityError
from .research_agent_quotes import BOOK_FORMULA, FUTURES_FORMULA, QUOTE_FORMULAS
from .research_filing_comparison import FILING_FORMULA
from .research_models import AgentDirection, AgentRetestRequest, AgentTracking, Claim, EvidenceItem, Input, Reading


class Counterpoint(Input):
    ref: str
    direction: AgentDirection
    limit: str


class FollowUp(Input):
    ref: str
    test: Literal["repeat", "change"]


class ConditionReview(Input):
    anchor: str
    observed: str
    delta: str
    direction: AgentDirection


class RetestReview(Input):
    earlierCloseRef: str
    currentCloseRef: str
    ref: str
    earlierDirection: AgentDirection


class QuantitativeDraft(Input):
    basis: str
    observations: dict[str, AgentDirection] = Field(min_length=1, max_length=4)
    risk: Counterpoint
    follow: FollowUp
    verdict: Literal["initial", "inconclusive", "challenged", "supported"]
    verification: ConditionReview | None = None
    retestCheck: RetestReview | None = None


def _metrics(payload: dict, evidence: list[EvidenceItem]) -> dict[str, EvidenceItem]:
    topic = payload["topic"]
    measured = payload["computedReadings"]
    sources = {item.id for i, item in enumerate(evidence, 1) if f"E{i}" in payload["triggerRefs"]}
    return {
        f"E{i}": item for i, item in enumerate(evidence, 1)
        if f"E{i}" in measured and item.calculation and item.calculation.formula in ALLOWED
        and (item.instruments[:1] == [topic] or f"E{i}" in payload.get("revisionRefs", []) or (
            item.calculation.formula in (*QUOTE_FORMULAS, MACRO_FORMULA)
            and item.calculation.inputEvidenceIds[0] in sources
        ))
    }


def offer_plan(payload: dict, evidence: list[EvidenceItem]) -> bool:
    """Only offer when the trigger and all required facts can be described by measurements."""
    if payload.get("eventWindows") or payload.get("reportAsOf") or len(payload["triggerRefs"]) != 1:
        return False
    basis, = payload["triggerRefs"]
    previous = payload.get("previous", {})
    check = previous.get("comparison")
    metric = payload.get("metricCheck", {})
    if metric.get("ref") and (check or metric.get("currentCloseRef") != basis
                              or metric.get("earlierCloseRef") not in previous.get("refs", [])):
        return False
    if check and (check["result"] not in ("met", "missed") or check.get("observed") != basis
                  or check.get("anchor") not in previous.get("refs", []) or not check.get("delta")
                  or check.get("earlierObservation") or check.get("revisedBaseline") or check.get("fromSeries")):
        # An intervening observation, revised baseline or missing target
        # needs the full analyst to explain the observation chronology.
        return False
    trigger = next((row for row in payload["evidence"] if row["ref"] == basis), None)
    filings = payload.get("filingChangeRefs", {})
    if (not trigger or trigger["kind"] not in ("price", "macro") and basis not in filings and not payload.get("quoteRef")
            or filings and not filings.get(basis)):
        return False
    metrics = _metrics(payload, evidence)
    if not metrics:
        return False
    required = list(dict.fromkeys(ref for group in payload.get("crossChecks", []) for ref in group["refs"]))
    required.extend(payload.get("revisionRefs", []))
    if quote := payload.get("quoteRef"):
        required.append(quote)
    if volume := payload.get("volumeRef"):
        required.append(volume)
    if adaptive := payload.get("adaptiveReview", {}).get("ref"):
        required.append(adaptive)
    if observed := payload.get("metricCheck", {}).get("ref"):
        required.append(observed)
    required = list(dict.fromkeys(required))
    if filings and not set(filings[basis]).intersection(required):
        required.extend(filings[basis][:1])
    if recovered := payload.get("recoveredRefs"):
        if not set(recovered).intersection(required):
            required.extend([ref for ref in recovered if ref in metrics][:1])
    if not set(required) <= metrics.keys() or len(required) > 4:
        return False
    if filings:
        # A price path is not a counterexample to a change in income. Keep
        # every mandatory measurement, but focus this repair on the statement.
        # Both the first draft and the independent review see all tool results.
        relevant = set(filings[basis]).union(required)
        metrics = {ref: item for ref, item in metrics.items() if ref in relevant}
        payload["computedReadings"] = {ref: payload["computedReadings"][ref] for ref in metrics}
    # The response skeleton suggests relevant IDs, never signs, limits or hypotheses.
    priority = (SPREAD_FORMULA, RETURN_FORMULA, VOLUME_FORMULA, FILING_FORMULA)
    if not required:
        for formula in priority:
            refs = [ref for ref, item in metrics.items() if item.calculation.formula == formula]
            if refs:
                required = refs[:1]
                if formula == SPREAD_FORMULA:
                    own = metrics[required[0]].calculation.inputEvidenceIds[0]
                    required.extend(ref for ref, item in metrics.items() if item.id == own)
                break
    if not required:
        required = list(metrics)[:1]
    if filings:
        risk = next(ref for ref in required if ref in filings[basis])
    else:
        risk = next((ref for ref, item in metrics.items() if item.calculation.formula == DRAWDOWN_FORMULA), required[0])
    if len(metrics) > 4:
        # A corrective draft has at most four observations. Prioritize all
        # required facts, a counterpoint and distinct measurements over
        # many variants of the same metric. No filtering during the audit.
        choices = list(dict.fromkeys([*required, risk]))
        for formula in (*priority, DRAWDOWN_CHANGE, VOLATILITY_CHANGE):
            ref = next((ref for ref, item in metrics.items() if item.calculation.formula == formula), None)
            if ref and ref not in choices and len(choices) < 4:
                choices.append(ref)
        metrics = {ref: metrics[ref] for ref in choices}
        payload["computedReadings"] = {ref: payload["computedReadings"][ref] for ref in choices}
    if any(item.calculation.formula in (DRAWDOWN_CHANGE, VOLATILITY_CHANGE, *REVISION_LABELS, *QUOTE_FORMULAS)
           for item in metrics.values()):
        # In particular, a new snapshot can mean no change, and a
        # shallower drawdown has positive change despite a negative level.
        by_id = {item.id: ref for ref, item in metrics.items()}
        payload["planMeasurements"] = {
            by_id[check.evidenceId]: {"value": metrics[by_id[check.evidenceId]].value,
                                     "referenceValue": check.referenceValue}
            for check in direction_checks(list(metrics.values()), set(by_id))
        }
    applicable = {ref: ALLOWED[item.calculation.formula] for ref, item in metrics.items()}
    payload["riskChoices"] = {ref: {key: LIMITS[key] for key in keys} for ref, keys in applicable.items()}
    payload["planTemplate"] = {
        "action": "final",
        "plan": {
            "basis": basis, "observations": dict.fromkeys(required, "<方向>"),
            "risk": {"ref": risk, "direction": "<方向>", "limit": "<对应的局限代码>"},
            "follow": {"ref": required[0], "test": "<核查方式>"},
            "verdict": "inconclusive" if payload.get("previous") else "initial",
        },
    }
    if metric.get("ref"):
        proof = {key: metric[key] for key in ("earlierCloseRef", "currentCloseRef", "ref")}
        payload["planTemplate"]["plan"]["retestCheck"] = {**proof, "earlierDirection": "<上次方向>"}
    if check:
        rows = {f"E{i}": item for i, item in enumerate(evidence, 1)}
        before, after, delta = (rows.get(check[key]) for key in ("anchor", "observed", "delta"))
        if (not before or not after or not delta or not delta.calculation or delta.value is None
                or delta.calculation.formula != OBSERVATION_FORMULA
                or delta.calculation.inputEvidenceIds != [after.id, before.id]):
            return False
        # The prior hypothesis and the new signal can point in a different
        # direction. Ask about the actual pair before any unrelated metrics.
        proof = {key: check[key] for key in ("anchor", "observed", "delta")}
        plan = payload["planTemplate"]["plan"]
        payload["planTemplate"]["plan"] = {
            "verification": {**proof, "direction": "<实测方向>"}, "verdict": plan.pop("verdict"), **plan,
        }
        payload["observedDifference"] = {
            "metric": after.title, "unit": after.unit, "ref": check["delta"],
            "anchor": {"ref": check["anchor"], "value": before.value},
            "observed": {"ref": check["observed"], "value": after.value},
            "value": delta.value, "referenceValue": 0,
        }
    return True


def _observation_gap(item: EvidenceItem) -> int:
    # macro_change constructs the label from the verified observation count.
    count = item.title.rpartition(" · 相隔 ")[2].removesuffix(" 次观测的变化量")
    if not count.isdecimal() or len(count) > 4 or int(count) == 0:
        raise QualityError("宏观指标缺少可核查的观测间隔，请重新调用 macro_window。")
    return int(count)


def _fact(item: EvidenceItem, direction: AgentDirection) -> str:
    formula = item.calculation.formula
    if formula in REVISION_LABELS:
        return REVISION_LABELS[formula] + {"higher": "为正", "lower": "为负", "unchanged": "为零"}[direction]
    if formula == MACRO_FORMULA:
        length = _observation_gap(item)
        base = "上次观测" if length == 1 else f"{length}次观测前"
        if direction == "unchanged":
            return f"与{base}持平"
        return f"较{base}" + ("上升" if direction == "higher" else "下降")
    if formula in QUOTE_FORMULAS:
        name = "该结果的盘口中点" if formula == BOOK_FORMULA else item.title.rpartition(" · ")[0]
        relative = {"higher": "高于", "lower": "低于", "unchanged": "等于"}[direction]
        return f"{name}{relative}前次可比快照"
    if formula == FILING_FORMULA:
        name = item.title.partition(" · ")[0]
        column = "上年同期" if item.title.endswith("同比变动") else "对照日"
        relative = {"higher": "高于", "lower": "低于", "unchanged": "等于"}[direction]
        return f"{name}{relative}{column}"
    if formula == VOLUME_FORMULA:
        relative = {"higher": "高于", "lower": "低于", "unchanged": "等于"}[direction]
        return f"当期成交量{relative}此前 {VOLUME_PERIOD} 期均量"
    if formula == SPREAD_FORMULA:
        pair, _, label = item.title.partition(" · ")
        relation = {"higher": "跑赢", "lower": "跑输", "unchanged": "持平于"}[direction]
        return f"{label.removesuffix('收益差')}内{relation} {pair.partition(' 相对 ')[2]}"
    label = item.title.partition(" · ")[2]
    if formula == RETURN_FORMULA:
        # Consecutive input sessions do not imply consecutive daily gains.
        horizon = label.removeprefix("连续 ").removesuffix("收盘收益率")
        label = ("单日" if horizon == "1 期" else f"近 {horizon}累计") + "收益率"
    if formula in (DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA):
        return label + ("为负" if direction == "lower" else "为零")
    if formula in (DRAWDOWN_CHANGE, VOLATILITY_CHANGE):
        label = label.removeprefix("相邻 ").removesuffix("变化")
        moves = ("变浅", "加深") if formula == DRAWDOWN_CHANGE else ("上升", "下降")
        return label + "较前期" + {"higher": moves[0], "lower": moves[1], "unchanged": "持平"}[direction]
    return label + {"higher": "为正", "lower": "为负", "unchanged": "为零"}[direction]


def _verified_condition(plan: QuantitativeDraft, payload: dict, evidence: list[EvidenceItem]) -> Claim | None:
    check = payload.get("previous", {}).get("comparison")
    proof = plan.verification
    metric = payload.get("metricCheck", {})
    if metric.get("ref"):
        pair = plan.retestCheck
        if (not pair or proof or check or pair.currentCloseRef != plan.basis or pair.ref not in plan.observations
                or any(getattr(pair, key) != metric[key] for key in ("earlierCloseRef", "currentCloseRef", "ref"))):
            raise QualityError("retestCheck 需要前后收盘与复测编号，并在 observations 中核对本次复测方向。")
        old, base = metric["earlierValue"], metric["referenceValue"]
        earlier = "higher" if old > base else "lower" if old < base else "unchanged"
        current = plan.observations[pair.ref]  # Already checked against the tool output by compose().
        if pair.earlierDirection != earlier or (current == earlier) != (metric["status"] == "continued"):
            raise QualityError("请分别比较两次读数与固定基准的大小，不要比较两次读数之差。")
        actual = "supported" if metric["matchesTest"] else "challenged"
        if plan.verdict not in ("inconclusive", actual):
            raise QualityError("复测结果与 verdict 不符，请核对上次检验的是方向延续还是改变。")
        relation = {"higher": "高于", "lower": "低于", "unchanged": "等于"}
        result = "延续" if current == earlier else "改变"
        return Claim(text=f"同口径复测的指标在登记时{relation[earlier]}基准，本次{relation[current]}基准，方向{result}。",
                     evidenceIds=[pair.earlierCloseRef, pair.currentCloseRef, pair.ref])
    if plan.retestCheck:
        raise QualityError("本次未取得同一指标的复测结果，不得提交 retestCheck。")
    if not check:
        if proof or plan.verdict in ("supported", "challenged"):
            raise QualityError("没有可直接核查的方向条件。请按本轮模板填写 verdict，不添加 verification。")
        return None
    if not proof or any(getattr(proof, key) != check[key] for key in ("anchor", "observed", "delta")):
        raise QualityError("verification 须引用上次基准、本次观测及两者的差额。")
    rows = {f"E{i}": item for i, item in enumerate(evidence, 1)}
    delta = rows[proof.delta]
    if (not delta.calculation or delta.calculation.formula != OBSERVATION_FORMULA or delta.value is None
            or delta.calculation.inputEvidenceIds != [rows[proof.observed].id, rows[proof.anchor].id]
            or proof.observed != plan.basis):
        raise QualityError("核查基准、观测和差额的输入关系无法还原。")
    actual = "higher" if delta.value > 0 else "lower" if delta.value < 0 else "unchanged"
    met = check["result"] == "met"
    if proof.direction != actual or (actual == check["direction"]) != met:
        raise QualityError("verification.direction 需要填写实际观测方向，不能直接照抄原来的预期。")
    if plan.verdict not in ("inconclusive", "supported" if met else "challenged"):
        raise QualityError("对上次判断的态度与方向条件不兼容。证据仍不充分可选 inconclusive。")
    relative = {"higher": "高于", "lower": "低于", "unchanged": "等于"}[actual]
    label = "已满足" if met else "未满足"
    return Claim(text=f"核查时的读数{relative}原基准，上次登记的方向条件{label}。",
                 evidenceIds=[proof.anchor, proof.observed, proof.delta])


def compose(plan: QuantitativeDraft, payload: dict, evidence: list[EvidenceItem]) -> tuple[Reading, AgentTracking]:
    if "planTemplate" not in payload or [plan.basis] != payload["triggerRefs"]:
        raise QualityError("定量初稿只能在指定修订轮提交，basis 必须引用本次触发材料。")
    metrics = _metrics(payload, evidence)
    by_id = {item.id: ref for ref, item in metrics.items()}
    expected = {by_id[row.evidenceId]: row.direction for row in direction_checks(list(metrics.values()), set(by_id))}
    risk = plan.risk
    for ref, sign in (*plan.observations.items(), (risk.ref, risk.direction)):
        if ref not in expected:
            raise QualityError("指标编号或方向不符。请只选择 computedReadings 中与本次任务相关的可比指标。")
        if expected[ref] != sign:
            # Only echo the locally issued alias. Never reflect a fabricated
            # key or tell the author which direction will pass the review.
            raise QualityError(f"指标 {ref} 方向不符。成交量倍数与一比较，收益、差额和回撤与零比较。")
    if risk.limit not in ALLOWED[metrics[risk.ref].calculation.formula]:
        raise QualityError("risk.limit 必须选择 riskChoices 中与该指标编号对应的局限代码。")
    if plan.follow.ref not in plan.observations:
        raise QualityError("follow.ref 必须选择 observations 中的一项，便于下期核查。")
    if any(not set(check["refs"]) <= plan.observations.keys() for check in payload.get("crossChecks", [])):
        raise QualityError("须在 observations 同时保留每组方向分歧中的两个编号。")
    if not set(payload.get("revisionRefs", [])) <= plan.observations.keys():
        raise QualityError("定量初稿须在 observations 分别核对 revisionRefs 内的所有变化。")
    if payload.get("quoteRef") and payload["quoteRef"] not in plan.observations:
        raise QualityError("定量初稿须在 observations 引用同一合约的快照差额。")
    if payload.get("volumeRef") and payload["volumeRef"] not in plan.observations:
        raise QualityError("定量初稿须在 observations 引用已复算的成交量倍数。")
    if (changes := payload.get("filingChangeRefs", {}).get(plan.basis)) and not set(changes).intersection(plan.observations):
        raise QualityError("定量初稿须引用本次财报中已复算的差额。")
    verification = _verified_condition(plan, payload, evidence)
    statements = {ref: _fact(metrics[ref], sign) for ref, sign in plan.observations.items()}
    focus = plan.follow.ref
    formula = metrics[focus].calculation.formula
    when = {
        **dict.fromkeys(REVISION_LABELS, "下次取得可比较的两版统计数据后"),
        FILING_FORMULA: "下一份同口径申报发布后", BOOK_FORMULA: "下次取得同一规则下的有效盘口后",
        FUTURES_FORMULA: "下次取得同一合约的有效报价后", MACRO_FORMULA: "下期发布后用相同观测间隔复算",
    }.get(formula, "下次收盘后用同一口径复算")
    test = "是否仍成立" if plan.follow.test == "repeat" else "是否已不再成立"
    symbol = payload["topic"].partition(":")[2] or payload["topic"]
    if formula == FUTURES_FORMULA:
        symbol = "永续合约"
    elif formula == BOOK_FORMULA:
        symbol = f"合约 {symbol[:20]}"
    if payload.get("revisionRefs") or formula == MACRO_FORMULA:
        symbol = metrics[focus].title.partition(" · ")[0]
    macro_only = all(metrics[ref].calculation.formula == MACRO_FORMULA for ref in statements)
    if macro_only:
        statements = dict(sorted(statements.items(), key=lambda pair: _observation_gap(metrics[pair[0]])))
    finding = "，".join(statements.values())
    lead = f"按同一归档版本，{symbol}最新读数" if macro_only else f"{symbol} 的本次观测中，"
    risk_text = LIMITS[risk.limit]
    if risk.ref not in statements:
        risk_text = f"{_fact(metrics[risk.ref], risk.direction)}。{risk_text}"
    reading = Reading(
        headline=f"{symbol} {'，'.join(list(statements.values())[:2])}",
        summary=[Claim(text=f"{lead}{finding}。", evidenceIds=[plan.basis, *statements])],
        risks=[Claim(text=risk_text, evidenceIds=[risk.ref])],
        nextChecks=[Claim(text=f"{when}，检查「{statements[focus]}」{test}。", evidenceIds=[focus])],
    )
    if verification:
        reading.summary.insert(0, verification)
    retest = (AgentRetestRequest(evidenceId=focus, test=plan.follow.test)
              if focus in payload.get("retestRefs", ()) else None)
    return reading, AgentTracking(verdict=plan.verdict, watch="any", retest=retest)
