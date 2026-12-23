"""Explicit end-to-end model check. Only the chosen model crosses the isolation boundary."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from .demo import DEMO_FETCHED_AT, DemoUsEquityProvider
from .market import overview_for
from .research_analysis import BENCHMARK_ID, find_signals, price_marks
from .research_autonomy import scan
from .research_models import AgentProbeResult, AgentTaskResult, EvidenceItem, Reading, ResearchReport
from .research_orchestrator import ResearchTaskExecutor
from .research_sources import SourceBatch
from .research_store import ResearchStore
from .research_tools import ResearchToolRegistry


SUBJECT = "XNAS:MU"
QUESTION = (
    "合成样例验证。核查 MU 相对 SPY 的区间表现和中途回撤。"
    "分别调用 relative_window（benchmark 为 ARCX:SPY）和 risk_window，sessions 均为 20。"
    "在 summary 中引用触发证据、标的自身收益和收益差，在 risks 中引用最大回撤，下一步给出具体检查条件。"
)


def sample_task(engine, now, *, provider=None, benchmark=True, archive_bars=True,
                disclosure: EvidenceItem | None = None) -> AgentTaskResult:
    provider = provider or DemoUsEquityProvider()
    assets = (SUBJECT, BENCHMARK_ID) if benchmark else (SUBJECT,)
    snapshots = {item.id: overview_for(item, provider.snapshot(item.id)) for item in provider.instruments()
                 if item.id in assets}
    marks, evidence = price_marks(snapshots, "close", now)
    if disclosure:
        evidence.append(disclosure)
    return register_sample(engine, now, SUBJECT, marks, evidence, snapshots=snapshots, archive_bars=archive_bars)


def save_sample(engine, now, marks, evidence, *, snapshots=None, archive_bars=True, batch=None) -> str:
    """Archive only invented data on the disposable store supplied by the probe."""
    snapshots = snapshots or {}
    run = engine.store.claim("close", now, None, None)
    report = ResearchReport(
        id=run.id, period="close", createdAt=now, previousId=None, taskId=None, method="rules", model=None,
        statusLabel="合成样例", focus=[], marks=marks, changes=[], evidence=evidence, sources=[], events=[],
        signals=find_signals(marks, snapshots), relationships=[], analogues=[], theses=[], calendar=[], limitations=[],
        reading=Reading(headline="合成样例", summary=[], risks=[], nextChecks=[]),
    )
    engine.store.finish(run, now, report=report, snapshots=snapshots if archive_bars else {}, batch=batch or SourceBatch())
    return report.id


def register_sample(engine, now, topic: str, marks, evidence, *, snapshots=None, archive_bars=True,
                    batch=None, demo=True) -> AgentTaskResult:
    """Use the real archive format, candidate planner and claims on a disposable store."""
    save_sample(engine, now, marks, evidence, snapshots=snapshots, archive_bars=archive_bars, batch=batch)
    tasks = scan(engine, now, 2, demo=demo) or []
    sample = next((task for task in tasks if task.origin and task.origin.topic == topic), None)
    if sample is None:
        raise ValueError("probe_subject_unavailable")
    return sample


def diagnose(task: AgentTaskResult) -> AgentProbeResult:
    def cited(name, claims, count=1):
        refs = {ref for claim in claims for ref in claim.evidenceIds}
        # The relative tool returns spread and own return first. A spread alone
        # cannot establish whether the subject itself rose or fell.
        return any(step.tool == name and step.status == "ok" and step.arguments.get("sessions") == 20
                   and (name != "relative_window" or step.arguments.get("benchmark") == BENCHMARK_ID)
                   and len(step.evidenceIds) >= count and set(step.evidenceIds[:count]) <= refs for step in task.steps)

    benchmark = cited("relative_window", task.reading.summary if task.reading else [], 2)
    risk = cited("risk_window", task.reading.risks if task.reading else [])
    reviewed = bool(task.status == "completed" and task.reviews and task.reviews[-1].outcome == "verified"
                    and task.modelCalls and task.modelCalls[-1].phase == "challenge")
    if task.failure:
        # Return host diagnostics only. The provider response and generated report are discarded.
        detail = {"credentials": "请检查鉴权和模型权限。", "configuration": "请检查地址、模型名和 JSON 输出支持。",
                  "timeout": "模型响应超时。", "rate_limit": "模型服务限流，请稍后重试。",
                  "unavailable": "暂时无法连接模型。"}[task.failure.code]
    elif not reviewed:
        detail = task.reviews[-1].detail if task.reviews else "未能完成多轮调查和复核，请核对模型及超时设置。"
    elif not benchmark or not risk:
        detail = "多轮调用可用。请核对结论能否同时引用标的收益和同期收益差，并在风险中引用最大回撤。"
    else:
        detail = "已通过工具调用、指定结果引用和反证复核流程。合成测试不评价真实研究质量。"
    return AgentProbeResult(
        verified=benchmark and risk and reviewed, benchmarkCited=benchmark, drawdownCited=risk,
        challengePassed=reviewed, model=task.model, calls=task.modelCalls, toolCalls=task.toolCalls, detail=detail,
    )


async def check_model(model, approved=None) -> AgentProbeResult:
    """Build a new in-memory archive with no credentials, settings, scheduler or notification targets."""
    now = max(DEMO_FETCHED_AT, datetime.now(UTC))
    store = ResearchStore()
    engine = SimpleNamespace(store=store, local_model=model, automatic=True)
    try:
        building = asyncio.create_task(asyncio.to_thread(sample_task, engine, now))
        try:
            sample = await asyncio.shield(building)
        except asyncio.CancelledError:
            await asyncio.gather(building, return_exceptions=True)
            raise
        executor = ResearchTaskExecutor(model, ResearchToolRegistry(), engine, demo=True,
                                        clock=lambda: max(now, datetime.now(UTC)), timeout_seconds=240)
        result = await executor.run(QUESTION, max_rounds=6, max_tool_calls=8, origin=sample.origin,
                                    task_id=sample.id, created_at=now, approved=approved)
        return diagnose(result)
    finally:
        store.close()
