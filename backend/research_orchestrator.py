"""Bounded multi-round execution for the Richman analyst tools."""

import asyncio
import json
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Literal
from collections.abc import Awaitable, Callable
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

from .research_model import LocalResearchModel, ModelReadError
from .research_models import AgentTaskResult, AgentTaskStep, AgentToolDefinition, Claim, Reading
from .research_tools import ResearchToolRegistry, ToolContext, ToolOutput


class AgentToolCall(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)


class AgentTurn(BaseModel):
    action: Literal["tools", "final"]
    toolCalls: list[AgentToolCall] = Field(default_factory=list, max_length=4)
    reading: Reading | None = None
    limitations: list[str] = Field(default_factory=list, max_length=8)


class AgentExecutionError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _json(value: Any, limit: int = 7000) -> Any:
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError, RecursionError):
        encoded = json.dumps({"status": "unserializable"}, ensure_ascii=False)
    if len(encoded.encode()) > limit:
        encoded = encoded.encode()[:limit].decode("utf-8", errors="ignore") + "…"
    try:
        return json.loads(encoded)
    except json.JSONDecodeError:
        return encoded


def _tool_definitions(definitions: list[AgentToolDefinition]) -> list[dict[str, Any]]:
    return [definition.model_dump(mode="json") for definition in definitions]


def _reading_with_ids(reading: Reading, aliases: dict[str, str]) -> Reading:
    sections: dict[str, list[Claim]] = {}
    for section in ("summary", "risks", "nextChecks", "pendingJudgments"):
        rows = []
        for claim in getattr(reading, section):
            if not all(ref in aliases for ref in claim.evidenceIds):
                raise AgentExecutionError("invalid_citations")
            rows.append(claim.model_copy(update={"evidenceIds": [aliases[ref] for ref in claim.evidenceIds]}))
        sections[section] = rows
    return reading.model_copy(update=sections)


class ResearchTaskExecutor:
    def __init__(self, model: LocalResearchModel, registry: ResearchToolRegistry, engine,
                 *, prediction_markets=None, clock=None, timeout_seconds: float = 180):
        self.model = model
        self.registry = registry
        self.engine = engine
        self.prediction_markets = prediction_markets
        self.clock = clock or (lambda: datetime.now(UTC))
        self.timeout_seconds = timeout_seconds

    async def run(self, question: str, *, max_rounds: int = 4, max_tool_calls: int = 12,
                  scopes: set[str] | None = None, task_id: str | None = None,
                  created_at: datetime | None = None, template: str | None = None,
                  cancel_event: asyncio.Event | None = None,
                  on_update: Callable[[AgentTaskResult], Awaitable[None]] | None = None) -> AgentTaskResult:
        task_id = task_id or uuid4().hex
        created = (created_at or self.clock()).astimezone(UTC)
        allowed_scopes = frozenset({"public", *(scopes or {"public"})})
        definitions = self.registry.definitions()
        evidence = []
        evidence_ids: set[str] = set()
        steps: list[AgentTaskStep] = []
        tool_results: list[dict[str, Any]] = []
        limitations: list[str] = []
        calls = 0
        started = monotonic()

        def result(status: str, *, reading=None, rounds=0, extra: list[str] | None = None) -> AgentTaskResult:
            all_limits = list(dict.fromkeys([*limitations, *(extra or [])]))
            return AgentTaskResult(
                id=task_id, createdAt=created, question=question, status=status, model=self.model.name,
                template=template if template == "cross_asset" else None,
                rounds=rounds, toolCalls=calls, reading=reading, evidence=evidence,
                steps=steps, limitations=all_limits,
            )

        async def notify(status: str, *, reading=None, rounds=0, extra: list[str] | None = None) -> None:
            if on_update is not None:
                await on_update(result(status, reading=reading, rounds=rounds, extra=extra))

        def cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        for round_number in range(1, max_rounds + 1):
            if cancelled():
                return result("cancelled", rounds=round_number - 1, extra=["任务已由用户取消。"])
            remaining = self.timeout_seconds - (monotonic() - started)
            if remaining <= 0:
                return result("needs_review", rounds=round_number - 1, extra=["研究任务超过时间上限。"])
            payload = {
                "question": question[:240],
                "round": round_number,
                "maxRounds": max_rounds,
                "remainingToolCalls": max_tool_calls - calls,
                "tools": _tool_definitions(definitions),
                "evidence": [
                    {"ref": f"E{index}", **item.model_dump(mode="json", exclude_none=True)}
                    for index, item in enumerate(evidence, 1)
                ],
                "toolResults": tool_results[-12:],
            }
            system = (
                "你是 Richman 的金融研究任务编排器，只能使用输入中列出的只读工具。"
                "先判断现有证据是否足够。证据不足时输出 action=tools 并选择一个或多个工具，"
                "工具参数必须是 JSON 对象。拿到工具结果后可以继续调用工具。"
                "证据充分时输出 action=final，并给出 reading。"
                "最终 reading 的每条 summary、risks、nextChecks 和 pendingJudgments 都必须引用输入 evidence 中的 E 编号。"
                "不要编造标的、数据、来源、日期或引用。不要给出交易指令或收益承诺。"
                '只输出 JSON，格式为 {"action":"tools|final","toolCalls":[],"reading":null,"limitations":[]}。'
            )
            if template == "cross_asset":
                system += (
                    "当前使用跨资产自主分析模板。优先同时核查股票或其他传统资产、加密资产和 Polymarket。"
                    "至少比较一个行情概览、一个加密资产概览或列表，以及一个预测市场目录或详情。"
                    "最终明确写出共振、背离、时间窗口和数据新鲜度，不能把概率当成价格收益。"
                )
            try:
                raw = await asyncio.wait_for(self.model.complete_json(system, payload), remaining)
                turn = AgentTurn.model_validate_json(raw)
            except TimeoutError:
                return result("needs_review", rounds=round_number - 1, extra=["模型响应超过时间上限。"])
            except ModelReadError as error:
                return result("failed", rounds=round_number - 1, extra=[f"模型调用失败：{error.status}。"])
            except (ValidationError, ValueError, TypeError):
                return result("failed", rounds=round_number - 1, extra=["模型返回了无法校验的任务指令。"])

            if cancelled():
                return result("cancelled", rounds=round_number - 1, extra=["任务已由用户取消。"])

            if turn.action == "final":
                if turn.reading is None:
                    return result("failed", rounds=round_number, extra=["模型没有返回研究结论。"])
                try:
                    reading = _reading_with_ids(turn.reading, {f"E{i}": item.id for i, item in enumerate(evidence, 1)})
                except AgentExecutionError as error:
                    return result("failed", rounds=round_number, extra=[f"模型引用校验失败：{error.code}。"])
                limitations.extend(turn.limitations)
                return result("completed", reading=reading, rounds=round_number)

            if not turn.toolCalls:
                return result("failed", rounds=round_number, extra=["模型没有选择工具。"])
            if calls + len(turn.toolCalls) > max_tool_calls:
                return result("needs_review", rounds=round_number - 1, extra=["工具调用次数达到任务上限。"])

            context = ToolContext(
                engine=self.engine, scopes=allowed_scopes, now=self.clock().astimezone(UTC),
                prediction_markets=self.prediction_markets,
            )
            for call in turn.toolCalls:
                if cancelled():
                    return result("cancelled", rounds=round_number - 1, extra=["任务已由用户取消。"])
                remaining = self.timeout_seconds - (monotonic() - started)
                if remaining <= 0:
                    return result("needs_review", rounds=round_number - 1, extra=["研究任务超过时间上限。"])
                at = monotonic()
                try:
                    output: ToolOutput = await asyncio.wait_for(
                        self.registry.acall(call.name, call.arguments, context), remaining,
                    )
                except TimeoutError:
                    return result("needs_review", rounds=round_number - 1, extra=["工具调用超过时间上限。"])
                duration = max(0, int((monotonic() - at) * 1000))
                serialized = _json(output.data)
                step = AgentTaskStep(
                    round=round_number, tool=call.name, arguments=call.arguments,
                    status="ok" if output.status == "ok" else "error", output=serialized,
                    error=output.error, evidenceIds=[item.id for item in output.evidence], durationMs=duration,
                )
                steps.append(step)
                calls += 1
                for item in output.evidence:
                    if item.id not in evidence_ids:
                        evidence_ids.add(item.id)
                        evidence.append(item)
                tool_results.append({
                    "tool": call.name, "status": output.status, "data": serialized,
                    "evidenceRefs": [f"E{index}" for index, item in enumerate(evidence, 1) if item.id in {x.id for x in output.evidence}],
                    "error": output.error, "limitations": output.limitations,
                })
                limitations.extend(output.limitations)
                await notify("running", rounds=round_number)

        return result("needs_review", rounds=max_rounds, extra=["达到最大研究轮次，等待人工复核。"])
