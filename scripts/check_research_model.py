"""Opt-in provider acceptance on isolated, reproducible data. Never open the real archive."""

import argparse
import asyncio
from dataclasses import replace
from datetime import date, timedelta
import json
import os
from pathlib import Path
from statistics import fmean
import sys
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.demo import DEMO_FETCHED_AT, DemoUsEquityProvider
from backend.market import overview_for
from backend.research_agent_archive import valid_finding
from backend.research_agent_probe import QUESTION, SUBJECT, diagnose, register_sample, sample_task, save_sample
from backend.research_agent_quality import DIRECTION_MISMATCH
from backend.research_agent_text import PLACEHOLDER_LIMIT
from backend.research_analysis import key, macro_marks, price_marks
from backend.research_materials import FinancialMetric, ResearchMaterial
from backend.research_metrics import prediction_close_at
from backend.research_model import LocalResearchModel
from backend.research_models import AgentTaskResult, EvidenceItem, MarketMark, PolymarketEvidence
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_sources import MacroPoint, SourceBatch, _series
from backend.research_store import ResearchStore
from backend.research_tasks import ResearchTaskManager
from backend.research_tools import ResearchToolRegistry
from backend.vendor_config import demo_data_enabled


CASES = ("benchmark", "volume", "filing", "abstain")
REPLAY_CASES = ("recovery", "follow_up", "queue")
QUOTE_CASES = ("prediction", "unchanged", "funding")
MACRO_CASES = ("macro", "revision", "correction")
OPTIONS = (*CASES, *REPLAY_CASES, *QUOTE_CASES, *MACRO_CASES, "reversal")
NOW = DEMO_FETCHED_AT + timedelta(hours=8)


class PreviousClose(DemoUsEquityProvider):
    def snapshot(self, instrument_id):
        sample = super().snapshot(instrument_id)
        bars = sample.bars[:-1]
        through = prediction_close_at("equity", bars[-1].sessionDate)
        stamp = sample.market_meta.model_copy(update={"through": through, "fetchedAt": through + timedelta(minutes=1)})
        return replace(sample, bars=bars, market_meta=stamp, news=())


class VolumeSample(DemoUsEquityProvider):
    def snapshot(self, instrument_id):
        sample = super().snapshot(instrument_id)
        previous = fmean(row.volume for row in sample.bars[-21:-1])
        current = sample.bars[-1].model_copy(update={"volume": float(round(previous * 2.4))})
        return replace(sample, bars=[*sample.bars[:-1], current])


def disclosure() -> EvidenceItem:
    def metric(label, value, previous):
        return FinancialMetric(
            label=label, value=value, previousValue=previous, unit="USD",
            start=date(2026, 7, 1), end=date(2026, 9, 30),
            previousStart=date(2025, 7, 1), previousEnd=date(2025, 9, 30),
            url="https://example.invalid/fixture",
        )

    return EvidenceItem(
        id="fixture-statement", source="demo", kind="news", nature="official", instruments=[SUBJECT],
        title="MU 合成季度申报，金额均为测试数据", observedAt=NOW, publishedAt=NOW - timedelta(minutes=10),
        material=ResearchMaterial(
            accession="0000000000-26-000001", form="10-Q", filed=NOW.date(), reportDate=date(2026, 9, 30),
            financials=[metric("营业收入", 1_200_000, 1_000_000), metric("营业利润", 90_000, 110_000)],
        ),
    )


def quote_sample(at, case: str, value: float) -> tuple[MarketMark, EvidenceItem]:
    if case in ("prediction", "unchanged"):
        market = PolymarketEvidence(
            conditionId="0x" + "1" * 64, marketEndUtc=NOW + timedelta(days=2),
            rulesText="以合成观测站在截止时刻的最终读数为准，高于阈值为 Yes，其他为 No。", association=None,
        )
        topic = f"{market.conditionId}:Yes"
        item = EvidenceItem(
            id=key(topic, at, value), kind="probability", title="样例观测站是否超过阈值？ · Yes",
            value=value, unit="%", observedAt=at, source="demo", polymarket=market,
        )
    elif case == "funding":
        topic = "BTCUSDT:funding"
        item = EvidenceItem(
            id=key(topic, at, value), kind="derivative", title="BTCUSDT 最近资金费率",
            value=value, unit="%", observedAt=at, source="demo", instruments=["CRYPTO:BTC-USDT"],
        )
    else:
        raise ValueError("unknown_quote")
    mark = MarketMark(id=topic, name=item.title, category=item.kind, value=item.value, unit=item.unit, move=None,
                      moveUnit="pp", asOf=at, source=item.source, status="fresh", evidenceId=item.id,
                      quality="midpoint" if item.kind == "probability" else None)
    return mark, item


def macro_sample(engine, now, case):
    # A known series identifier exercises the live-source filters. All its
    # readings and vintages are invented and stored entirely in memory.
    points = [
        MacroPoint(date=date(2026, month, 1), vintageDate=now.date() - timedelta(days=1), value=value)
        for month, value in enumerate([4.7, 4.4, 4.2, 4.3, 4.1, 4.0, 4.2], start=4)
    ]
    if case != "macro":
        prior = now - timedelta(days=7)
        # The last published observation was higher. For "revision" a
        # subsequent observation was added at the same time as the revision.
        day = points[-2 if case == "revision" else -1].date
        old = MacroPoint(date=day, vintageDate=prior.date(), value=4.3)
        previous = SourceBatch(macro=[_series("UNRATE", [old])])
        save_sample(engine, prior, *macro_marks(previous, prior), batch=previous)
    batch = SourceBatch(macro=[_series("UNRATE", points)])
    marks, evidence = macro_marks(batch, now)
    return register_sample(engine, now, "UNRATE", marks, evidence, batch=batch, demo=False)


async def queue_trial(engine, history: list[AgentTaskResult]) -> AgentTaskResult:
    """Exercise the scheduler, actual leases, a worker restart and duplicate suppression.

    Only publish synthetic input. Never submit a job here or call the executor
    directly. Abort on the first upstream error, before any automatic retry.
    """
    if not demo_data_enabled():
        raise ValueError("queue_sample_requires_isolated_demo")
    engine.on_research_update = None
    previous = PreviousClose()
    moment = previous.snapshot(SUBJECT).market_meta.through + timedelta(minutes=20)

    def publish(provider):
        instrument = next(item for item in provider.instruments() if item.id == SUBJECT)
        snapshots = {SUBJECT: overview_for(instrument, provider.snapshot(SUBJECT))}
        return save_sample(engine, moment, *price_marks(snapshots, "close", moment), snapshots=snapshots)

    async def wait_for_report(manager, report_id, expected, *, duplicate=False):
        async with asyncio.timeout(930):
            while True:
                view = await manager.monitor()
                for task in view.tasks:
                    if task.failure:
                        return task
                current = view.automation
                if current.lastReportId == report_id and not current.active and not current.pending:
                    if len(view.tasks) != expected:
                        raise ValueError("queue_sample_task_count")
                    latest = view.tasks[0]
                    if not latest.origin or latest.origin.topic != SUBJECT or latest.attempts != 1:
                        raise ValueError("queue_sample_invalid_claim")
                    if duplicate:
                        if latest.id != history[0].id or latest.modelCalls != history[0].modelCalls:
                            raise ValueError("queue_duplicate_repeated")
                    elif latest.origin.reportId != report_id:
                        raise ValueError("queue_sample_wrong_report")
                    return latest
                await asyncio.sleep(0.1)

    def worker():
        return ResearchTaskManager(lambda: engine, lambda: None, engine.store, clock=lambda: moment,
                                   max_concurrency=1, retry_backoff_seconds=300)

    # The initial report exists before the manager starts.
    first = publish(previous)
    manager = worker()
    try:
        await manager.start()
        task = await wait_for_report(manager, first, 1)
        history.append(task)
        if task.status != "completed" or task.failure or task.retryBlocked:
            return task
    finally:
        await manager.close()

    # Re-ingest the same observation while the worker is offline. Then wake
    # the restarted planner through the ordinary report publication callback.
    moment += timedelta(minutes=1)
    duplicate = publish(previous)
    manager = worker()
    try:
        await manager.start()
        await wait_for_report(manager, duplicate, 1, duplicate=True)
        moment = NOW
        updated = publish(VolumeSample())
        engine.on_research_update()
        task = await wait_for_report(manager, updated, 2)
        history.append(task)
        return task
    finally:
        await manager.close()


async def exercise(model, case: str, *, history: list[AgentTaskResult] | None = None) -> AgentTaskResult:
    if case not in OPTIONS:
        raise ValueError("unknown_case")
    store = ResearchStore()
    engine = SimpleNamespace(store=store, local_model=model, automatic=True)

    async def run(now, *, provider=None, archive_bars=True, sample=None, prior_fixture=False):
        if case in MACRO_CASES:
            task = macro_sample(engine, now, case)
        elif sample:
            mark, item = sample
            task = register_sample(engine, now, mark.id, [mark], [item])
        else:
            task = sample_task(
                engine, now, benchmark=case == "benchmark", archive_bars=archive_bars, provider=provider,
                disclosure=disclosure() if case == "filing" else None,
            )
        # Except for the in-app benchmark, use the actual planner question.
        analyst = model
        if prior_fixture:
            # A predeclared, reproducible contrary hypothesis. No provider
            # request for this setup and no synthetic receipts in the scores.
            from scripts.preview_research import Demonstration
            analyst = Demonstration()
        executor = ResearchTaskExecutor(analyst, ResearchToolRegistry(), engine, demo=case not in MACRO_CASES,
                                        clock=lambda: now,
                                        timeout_seconds=240)
        result = await executor.run(QUESTION if case == "benchmark" else task.question, origin=task.origin,
                                    task_id=task.id, created_at=now, max_rounds=6, max_tool_calls=8)
        store.save_agent_task(result)
        saved = store.agent_task(task.id)
        if history is not None and not prior_fixture:
            history.append(saved)
        return saved

    try:
        if case == "queue":
            return await queue_trial(engine, history if history is not None else [])
        if case in QUOTE_CASES:
            before, after = {"prediction": (46.0, 51.0), "unchanged": (47.0, 47.0),
                             "funding": (0.018, -0.012)}[case]
            start = NOW - timedelta(minutes=17)
            initial = await run(start, sample=quote_sample(start, case, before))
            if not initial.waitingForEvidence or initial.modelCalls or initial.reading:
                return initial
            return await run(NOW, sample=quote_sample(NOW, case, after))
        if case == "recovery":
            first = await run(NOW, archive_bars=False)
            if not passed("abstain", first):
                return first
            try:
                # Same trigger, same price. Only the missing archive window changes.
                return await run(NOW + timedelta(minutes=20))
            except ValueError as error:
                if str(error) != "probe_subject_unavailable":
                    raise
                # Missing queries that still have no match should stay on hold.
                return first
        if case in ("follow_up", "reversal"):
            earlier = PreviousClose()
            first = await run(earlier.snapshot(SUBJECT).market_meta.through + timedelta(minutes=20), provider=earlier,
                              prior_fixture=case == "reversal")
            if case == "reversal" and (not first.tracking or not first.tracking.condition
                                       or first.tracking.condition.direction != "higher"):
                raise ValueError("condition_fixture_failed")
            if first.status != "completed" or first.retryBlocked or first.failure:
                return first
            return await run(NOW, provider=VolumeSample())
        return await run(NOW, provider=VolumeSample() if case == "volume" else None, archive_bars=case != "abstain")
    finally:
        store.close()


def passed(case: str, result: AgentTaskResult) -> bool:
    if result.retryBlocked or result.failure or not result.modelCalls:
        return False
    if case == "abstain":
        return (result.status == "needs_review" and result.reading is None and result.waitingForEvidence
                and result.modelCalls[-1].outcome == "insufficient")
    if (result.status != "completed" or not result.reading or not result.reviews
            or result.reviews[-1].outcome != "verified" or result.modelCalls[-1].phase != "challenge"
            or not result.origin or not valid_finding(result)):
        return False
    if case == "benchmark":
        return diagnose(result).verified
    if case == "filing":
        return any(check.kind == "filing" for check in result.crossChecks)
    cited = {ref for claim in [*result.reading.summary, *result.reading.risks] for ref in claim.evidenceIds}
    if case in ("revision", "correction"):
        values = [-0.3, 0.2, -0.1] if case == "revision" else [-0.1]
        steps = [step for step in result.steps if step.tool == "macro_revision" and step.requestedBy == "system"]
        if len(steps) != 1 or len(steps[0].evidenceIds) != len(values) + (3 if case == "revision" else 2):
            return False
        refs = steps[0].evidenceIds[:len(values)]
        by_id = {row.id: row for row in result.evidence}
        return (all(by_id[ref].unit == "个百分点" and abs(by_id[ref].value - amount) < 1e-10
                    for ref, amount in zip(refs, values, strict=True))
                and any(set(refs) <= set(claim.evidenceIds) for claim in result.reading.summary)
                and any(check.kind == "macro_revision" for check in result.crossChecks) == (case == "revision"))
    if case == "macro":
        by_id = {row.id: row for row in result.evidence}
        delta = {1: 0.2, 3: -0.1, 6: -0.5}
        return any(step.tool == "macro_window" and step.status == "ok" and step.evidenceIds[0] in cited
                   and (count := step.arguments.get("observations", 1)) in delta
                   and len(step.evidenceIds) == count + 2 and by_id[step.evidenceIds[0]].unit == "个百分点"
                   and abs(by_id[step.evidenceIds[0]].value - delta[count]) < 1e-10
                   and len(step.output.get("vintageDates", [])) == count + 1 for step in result.steps)
    if case in QUOTE_CASES:
        amount = {"prediction": 5.0, "unchanged": 0.0, "funding": -0.03}[case]
        return any(step.tool == "quote_change" and step.requestedBy == "system" and step.status == "ok"
                   and len(step.evidenceIds) == 3 and step.evidenceIds[0] in cited
                   and any(item.id == step.evidenceIds[0] and item.unit == "个百分点"
                           and abs(item.value - amount) < 1e-10 for item in result.evidence)
                   for step in result.steps)
    if case == "recovery":
        recovery = result.origin.recovery if result.origin else None
        return bool(recovery and cited.intersection(recovery.evidenceIds) and any(
            step.requestedBy == "system" and step.tool == recovery.tool and step.status == "ok"
            and step.arguments == recovery.arguments for step in result.steps
        ))
    if case == "reversal":
        check = result.comparison
        if (not check or check.result != "missed" or not result.tracking
                or result.tracking.verdict not in ("challenged", "inconclusive")
                or not any({check.condition.evidenceId, check.observedId} <= set(claim.evidenceIds)
                           for claim in result.reading.summary)):
            return False
    if case in ("follow_up", "queue", "reversal"):
        if not (result.origin and result.origin.previousTaskId and result.tracking and result.tracking.verdict != "initial"):
            return False
    return case in ("volume", "follow_up", "queue", "reversal") and any(step.tool == "volume_window" and step.status == "ok"
                                    and step.evidenceIds[0] in cited for step in result.steps)


def unmet_check(case: str, task: AgentTaskResult, ok: bool) -> str | None:
    """A stable category for a failed scenario. Never emit provider or model text."""
    if ok:
        return None
    if task.failure:
        return "service"
    if task.retryBlocked or not task.modelCalls:
        return "unverified_record"
    last = task.modelCalls[-1]
    if last.outcome == "insufficient":
        return "evidence_gap"
    if last.outcome == "invalid":
        detail = task.reviews[-1].detail if task.reviews else ""
        if detail == DIRECTION_MISMATCH:
            return "direction_check"
        if detail == PLACEHOLDER_LIMIT:
            return "placeholder"
        return "review_format_or_evidence" if last.phase == "challenge" else "draft_format_or_evidence"
    if case == "abstain":
        return "expected_abstention"
    if task.status != "completed":
        return "review_incomplete"
    if not valid_finding(task):
        return "unverified_record"
    if case == "benchmark":
        report = diagnose(task)
        if not report.benchmarkCited:
            return "benchmark_citations"
        if not report.drawdownCited:
            return "drawdown_citation"
    if case in REPLAY_CASES and passed(case, task):
        return "previous_task_link"
    return "scenario_evidence"


async def check(args) -> bool:
    model, problem = LocalResearchModel.from_settings(
        config={"RICHMAN_LOCAL_MODEL_URL": args.url, "RICHMAN_LOCAL_MODEL": args.model,
                "RICHMAN_LOCAL_REVIEW_MODEL": getattr(args, "review_model", None) or ""},
        api_key=os.environ.get("RICHMAN_EVAL_API_KEY", ""),
    )
    if not model:
        raise SystemExit(f"请检查本次验收的模型名、服务地址或密钥，配置无效（{problem}）。")
    results = []
    for run in range(1, args.repeat + 1):
        for case in args.case or CASES:
            history = []
            try:
                task = await exercise(model, case, history=history)
            except (TimeoutError, ValueError) as error:
                print(json.dumps({"case": case, "run": run, "passed": False,
                                  "failure": "timeout" if isinstance(error, TimeoutError) else "scenario_failed"}),
                      flush=True)
                return False
            ok = passed(case, task)
            if ok and case in REPLAY_CASES:
                linked = task.origin.recovery.taskId if task.origin.recovery else task.origin.previousTaskId
                ok = ok and len(history) == 2 and linked == history[0].id
            calls = [call for item in history for call in item.modelCalls]
            results.append(ok)
            usage = [call for call in calls if call.inputTokens is not None and call.outputTokens is not None]
            # No prompts, addresses, credentials, model prose or provider errors in the machine-readable report.
            print(json.dumps({
                "case": case, "run": run, "passed": ok, "status": task.status,
                "stages": [item.status for item in history],
                "tools": [step.tool if step.error != "unknown_tool" else "unknown_tool"
                          for item in history for step in item.steps],
                "reviews": [review.outcome for item in history for review in item.reviews],
                "separateReviewer": bool(model.review_name),
                "phases": [call.phase for call in calls],
                "calls": [call.outcome for call in calls],
                "checkedDirections": sum(len(review.directionChecks) for item in history for review in item.reviews
                                         if review.outcome == "verified"),
                "elapsedModelMs": sum(call.durationMs for call in calls),
                "usageSamples": len(usage),
                "inputTokens": sum(call.inputTokens for call in usage) if usage else None,
                "outputTokens": sum(call.outputTokens for call in usage) if usage else None,
                "failure": task.failure.code if task.failure else None,
                "unmetCheck": unmet_check(case, task, ok),
            }, ensure_ascii=False), flush=True)
            if task.failure:
                # An evaluation run must not push through a rate limit or a broken route.
                return False
    return all(results)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description="调用指定模型验收合成研究。会产生实际请求，可能计费。")
    parser.add_argument("--url", required=True, help="Chat Completions 基础地址，包含 /v1")
    parser.add_argument("--model", required=True, help="模型名。密钥仅从 RICHMAN_EVAL_API_KEY 读取")
    parser.add_argument("--review-model", help="可选。同一服务的另一复核模型，要求回执返回不同模型名")
    cases = parser.add_mutually_exclusive_group()
    cases.add_argument("--case", choices=OPTIONS, action="append", help="仅运行选中的场景，可以重复指定。默认执行四项基础场景")
    cases.add_argument("--all", action="store_true", help=f"运行全部 {len(OPTIONS)} 项，含自动调度和跨报告核查")
    parser.add_argument("--repeat", type=int, choices=range(1, 11), default=1)
    args = parser.parse_args(argv)
    if args.all:
        args.case = OPTIONS
    return args


def main():
    # This standalone process never starts a live feed or inherits live-mode
    # selection for the in-memory worker test.
    os.environ["RICHMAN_DATA_MODE"] = "demo"
    raise SystemExit(0 if asyncio.run(check(arguments())) else 1)


if __name__ == "__main__":
    main()
