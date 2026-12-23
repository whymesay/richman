import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
import json
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import research_autonomy as auto
from backend.app import create_app
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DemoPolymarket
from backend.research_agent_archive import compare_observation, session_target, valid_finding
from backend.research_agent_acp import ACPResearchModel
from backend.research_investigation import Context, MacroWindow, RiskWindow, Window, prepare
from backend.tests.test_research_acp_transport import ADAPTER, GATEWAY
from backend.research_metrics import prediction_close_at
from backend.research_model import LocalResearchModel, ModelReadError
from backend.tests.test_research_model import completion, model_server
from backend.research_models import AgentAutomationPolicy, AgentCondition, AgentTaskRequest, AgentTaskResult, EvidenceItem, Signal
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_sources import SourceBatch
from backend.research_store import ResearchConflict, ResearchStore
from backend.research_tasks import ResearchTaskManager
from backend.research_tools import ResearchToolRegistry

NOW = datetime(2026, 12, 1, 17, tzinfo=UTC)
ROOT = "/api/v1/research/agent"
LOCAL = {"X-Richman-Action": "research", "Origin": "http://127.0.0.1:5173"}


def call(name="price_window", **args):
    return {"action": "tools", "toolCalls": [{"id": "request", "name": name, "arguments": args}]}


def final(refs, *, verdict="initial", watch="any", review=False):
    risk = "区间端点的表现无法说明期间每天的方向。" if review else "单日价格不能证实经营趋势。"
    return {
        "action": "final", "tracking": {"verdict": verdict, "watch": watch},
        "reading": {
            "headline": "短期价格与区间走势需要分别核对",
            "summary": [{"text": "本次观察与对照窗口口径不同。", "evidenceIds": refs}],
            "risks": [{"text": risk, "evidenceIds": [refs[-1]]}],
            "nextChecks": [{"text": "下个交易日收盘后核对方向是否逆转。", "evidenceIds": [refs[0]]}],
        },
    }


class Analyst:
    name = "loopback"
    max_tokens = None

    def __init__(self, *, repair=False, watch="any"):
        self.requests = []
        self.repair = repair
        self.watch = watch

    async def read(self, *args, **kwargs):
        raise ModelReadError("no_evidence")

    async def complete_json(self, system, payload):
        self.requests.append(payload)
        if not payload["toolResults"]:
            return json.dumps(call("price_window" if "price_window" in {t["name"] for t in payload["tools"]}
                                   else "compare_report"))
        refs = [payload["triggerRefs"][0]]
        if "previous" in payload:
            refs.extend(payload["previous"]["refs"][:1])
        refs.extend(payload["toolResults"][-1]["evidenceRefs"][:1])
        if self.repair and not payload.get("correction") and not payload.get("draft"):
            refs.append("E404")
        return json.dumps(final(refs, verdict="supported" if "previous" in payload else "initial", watch=self.watch,
                                review=bool(payload.get("draft"))))


class ConditionalAnalyst(Analyst):
    override = None

    async def complete_json(self, system, payload):
        answer = json.loads(await super().complete_json(system, payload))
        if answer["action"] == "final":
            result = payload.get("previous", {}).get("comparison", {}).get("result")
            if result in ("met", "missed"):
                check = payload["previous"]["comparison"]
                answer["reading"]["summary"][0]["evidenceIds"].extend([check["anchor"], check["observed"]])
            answer["tracking"]["verdict"] = self.override or {
                "missed": "challenged", "met": "supported", "pending": "inconclusive",
                "revision": "inconclusive", "incomparable": "inconclusive",
            }.get(result, "initial")
            if not result:
                answer["tracking"]["watch"] = "price"
                answer["tracking"]["condition"] = {"evidenceId": payload["testableRefs"][0], "direction": "higher"}
        return json.dumps(answer)


class FixedHorizon(ConditionalAnalyst):
    sessions = 5
    date_override = None

    async def complete_json(self, system, payload):
        reply = json.loads(await super().complete_json(system, payload))
        if reply["action"] != "final":
            return json.dumps(reply)
        condition = reply["tracking"].get("condition")
        if condition:
            condition["sessions"] = self.sessions
            reply["reading"]["nextChecks"][0]["text"] = "第五个交易日收盘后核对方向。"
            if self.date_override is not None:
                condition["targetDate"] = self.date_override
        if payload.get("previous", {}).get("comparison", {}).get("result") == "unobserved":
            reply["tracking"]["verdict"] = "inconclusive"
        return json.dumps(reply)


class RetestAnalyst(Analyst):
    def __init__(self, *, register=True, watch="price", tool="price_window", position=0):
        super().__init__(watch=watch)
        self.register = register
        self.tool = tool
        self.position = position

    async def complete_json(self, system, payload):
        self.requests.append(payload)
        args = {} if self.tool == "volume_window" else {"sessions": 5}
        if self.tool == "risk_window":
            args["comparison"] = "previous"
        if not payload["toolResults"]:
            return json.dumps(call(self.tool, **args))
        ref = payload["toolResults"][0]["evidenceRefs"][self.position]
        response = final([payload["triggerRefs"][0], ref],
                         verdict="inconclusive" if "previous" in payload else "initial", watch=self.watch,
                         review=bool(payload.get("draft")))
        response["reading"]["nextChecks"] = [{"text": "核对同一指标在下期的方向是否改变。", "evidenceIds": [ref]}]
        if self.register:
            response["tracking"]["retest"] = {"evidenceId": ref, "test": "change"}
        return json.dumps(response)


class AutonomousResearchTest(TestCase):
    def setUp(self):
        self.env = self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "research.db"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.app = create_app(research_store=self.store)
        self.engine = self.app.state.research
        self.now = NOW
        self.engine.now = lambda: self.now
        self.engine.assets = ["XNAS:MU"]
        self.markets = PredictionMarkets(DemoPolymarket(), now=self.engine.now)
        self.engine.local_model = Analyst()
        self.engine.automatic = True

    def test_report_title_only_reuses_an_already_cited_verified_close(self):
        class Respond(LocalResearchModel):
            choice = "selected"

            async def complete_json(self, system, payload):
                fact = next(row for row in payload["numericFacts"] if row["subject"] == "XNAS:MU")
                refs = fact["refs"]
                summary = {"factRef": fact["ref"], "evidenceIds": refs}
                if self.choice == "qualitative":
                    summary = {"text": "核对标的本期的公开收盘记录。", "evidenceIds": refs}
                return json.dumps({"reading": {
                    "headline": "MU 单日涨幅达到 98.78%", "summary": [] if self.choice == "partial" else [summary],
                    "risks": [{"text": "单一收盘价不能解释盘中路径。", "evidenceIds": refs}], "nextChecks": [],
                }})

        self.engine.local_model = reader = Respond("http://127.0.0.1:8007/v1", "fixture")
        for choice in ("selected", "qualitative", "partial"):
            reader.choice = choice
            self.now += timedelta(seconds=1)
            report = asyncio.run(self.engine.run("close", self.markets))
            self.assertEqual(report.method, "local_model")
            reading = report.reading
            self.assertNotIn("98.78%", reading.model_dump_json())
            if choice == "selected":
                fact = reading.summary[0]
                self.assertEqual(reading.headline, f"{fact.numericFact.endDate} · {fact.text}")
                self.assertIn("XNAS:MU", reading.headline)
                self.assertEqual(self.store.report(report.id).reading.headline, reading.headline)
            elif choice == "partial":
                self.assertIn("模型结论仍待验证", reading.headline)
                self.assertTrue(reading.summary[0].numericFact)
            else:
                self.assertNotIn("收益率", reading.headline)

    def report(self, revision="base", *, change_news=False, value=None, signal=False, session=None, snapshot=True):
        # Keep a real frozen snapshot; vary the observation ID like a provider correction.
        if not hasattr(self, "base"):
            self.base = asyncio.run(self.engine.run("close", self.markets))
            self.snapshots = self.store.snapshots(self.base.id)
        self.now += timedelta(minutes=1)
        run = self.store.claim("close", self.now, None, None)
        report = self.base.model_copy(deep=True)
        report.id = run.id
        report.createdAt = self.now
        report.marks = [mark for mark in report.marks if mark.id == "XNAS:MU"]
        report.signals = []
        report.evidence = [item for item in report.evidence if item.id == report.marks[0].evidenceId]
        report.evidence[0].id = report.marks[0].evidenceId = revision
        report.evidence[0].url = "https://example.org/private?token=private"
        if value is not None:
            report.evidence[0].value = report.marks[0].value = value
        if session:
            report.evidence[0].eventDate = report.marks[0].date = session
        if signal:
            report.signals.append(Signal(id="alert", kind="price", title="价格变动", detail="变动",
                                         instruments=["XNAS:MU"], evidenceIds=[revision]))
        if change_news:
            report.evidence.append(EvidenceItem(
                id="article", kind="news", source="demo", instruments=["XNAS:MU"], title="公开披露",
                observedAt=self.now, publishedAt=self.now,
            ))
        snapshots = self.snapshots.copy()
        if value is not None or session:
            series = snapshots["XNAS:MU"] = snapshots["XNAS:MU"].model_copy(deep=True)
            if session:
                series.bars = [bar for bar in series.bars if bar.sessionDate <= session]
                series.marketMeta.through = report.marks[0].asOf = prediction_close_at("equity", session)
            last = series.bars[-1]
            last.close = report.marks[0].value
            last.low, last.high = min(last.low, last.close), max(last.high, last.close)
        self.store.finish(run, self.now, report=report, snapshots=snapshots if snapshot else {}, batch=SourceBatch())
        return report

    def scan(self):
        return auto.scan(self.engine, self.now, 4, demo=True)

    def run_task(self, task, model=None):
        executor = ResearchTaskExecutor(model or self.engine.local_model, ResearchToolRegistry(),
                                        self.engine, clock=self.engine.now)
        result = asyncio.run(executor.run(task.question, origin=task.origin, task_id=task.id, created_at=task.createdAt))
        self.store.save_agent_task(result)
        return result

    def test_ranking_resolves_due_condition_before_news_and_ages_waiting_topic_across_restart(self):
        self.report("start", value=100, session=date(2026, 11, 25))
        first, = self.scan()
        self.run_task(first, ConditionalAnalyst())
        due = self.report("due", value=101, session=date(2026, 11, 27), change_news=True)
        # Second subject has disclosure priority at intake. Only after reading
        # the previous registration can the planner know the close is due.
        def competitor(report, signal=False):
            item = report.evidence[-1].model_copy(update={"instruments": ["XNAS:NVDA"]})
            report.evidence.append(item.model_copy(update={"id": "nvda-news"}))
            if signal:
                report.signals.append(Signal(id="event", kind="event", title="事件", detail="公告",
                                             instruments=["XNAS:MU"], evidenceIds=["article"]))
            with self.store.connect() as db:
                db.execute("UPDATE research_report SET data=? WHERE id=?", (report.model_dump_json(), report.id))
        competitor(due)
        task, = auto.scan(self.engine, self.now, 1, demo=True)
        self.assertEqual((task.origin.topic, task.priority), ("XNAS:MU", 65))
        self.assertEqual(task.origin.focusEvidenceIds, ["due", "article"])
        self.assertEqual(self.run_task(task, ConditionalAnalyst()).comparison.result, "met")
        self.now += timedelta(minutes=35)
        self.store.close()
        self.engine.store = self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        latest = self.report("fresh", value=105, change_news=True, signal=True)
        competitor(latest, signal=True)
        next_task, = auto.scan(self.engine, self.now, 1, demo=True)
        self.assertEqual((next_task.origin.topic, next_task.origin.reportId), ("XNAS:NVDA", latest.id))
        self.assertIn("等待提级", next_task.origin.reason)
        self.assertGreater(next_task.priority, 75)
        self.assertEqual(auto.status(self.engine, self.now).pending, 1)

    def test_direction_review_adds_another_horizon_after_two_misses_and_stops_after_success(self):
        class Rolling(ConditionalAnalyst):
            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if reply["action"] == "final":
                    reply["tracking"]["watch"] = "price"
                    reply["tracking"]["condition"] = {"evidenceId": payload["testableRefs"][0], "direction": "higher"}
                return json.dumps(reply)

        for day, value in ((23, 110), (24, 105), (25, 100), (27, 115), (30, 120)):
            self.report(str(day), value=value, session=date(2026, 11, day))
            queued, = self.scan()
            model = Rolling()
            task = self.run_task(queued, model)
            self.assertEqual(task.status, "completed", task.limitations)
            if day == 27:
                self.assertEqual(model.requests[0]["adaptiveReview"]["sessions"], 20)
                self.assertEqual(task.steps[0].requestedBy, "system")
                self.assertIn("连续两次未满足", task.reviews[-1].detail)
                self.assertIn(task.steps[0].evidenceIds[0], task.reading.summary[0].evidenceIds)
                saved = task
            else:
                self.assertNotIn("adaptiveReview", model.requests[0])
        replay = prepare(self.store, saved.origin, demo=True)
        self.assertEqual(replay.feedback.sessions, 20)
        self.assertEqual([x.result for x in replay.outcomes.items], ["missed", "missed"])

    def test_repeated_metric_changes_trigger_a_cited_cross_check_without_counting_predictions(self):
        class CitesReview(RetestAnalyst):
            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if "adaptiveReview" in payload and reply["action"] == "final":
                    reply["reading"]["risks"][0]["evidenceIds"].append(payload["adaptiveReview"]["ref"])
                return json.dumps(reply)
        for day, value in ((24, 1000), (25, 10), (27, 1100), (30, 1000)):
            self.report(str(day), value=value, session=date(2026, 11, day))
            queued, = self.scan()
            model = CitesReview()
            if day == 30:
                ignored = self.run_task(queued, RetestAnalyst())
                self.assertEqual(ignored.status, "needs_review")
                self.assertIn("adaptiveReview", ignored.reviews[-1].detail)
            task = self.run_task(queued, model)
            self.assertEqual(task.status, "completed", task.limitations)
            if day == 24:
                baseline = task
        history = model.requests[0]["previous"]
        self.assertNotIn("priorChecks", history)
        self.assertEqual([row["result"] for row in history["priorRetests"]], ["changed", "changed"])
        self.assertNotIn(baseline.id, json.dumps(model.requests))
        self.assertEqual([step.arguments for step in task.steps], [{"sessions": 5}, {"sessions": 20}])
        self.assertTrue(valid_finding(self.store.agent_task(task.id)))
        self.assertIn("改变方向", task.reviews[-1].detail)
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_task SET isolated=1 WHERE id=?", (baseline.id,))
        replay = prepare(self.store, queued.origin, demo=True)
        self.assertIsNone(replay.feedback.sessions)
        self.assertEqual(len(replay.feedback.metrics), 1)

    def test_retest_survives_data_gap_even_when_the_interim_task_switches_to_news(self):
        class OtherWindow(Analyst):
            async def complete_json(self, system, payload):
                if len(payload["toolResults"]) == 1:
                    return json.dumps(call("price_window", sessions=1))
                return json.dumps(final([payload["triggerRefs"][0], payload["toolResults"][-1]["evidenceRefs"][0]],
                                        verdict="inconclusive", watch="news", review=bool(payload.get("draft"))))

        self.report("start", value=1000, session=date(2026, 11, 25))
        first, = self.scan()
        source = self.run_task(first, RetestAnalyst())
        with patch.dict(self.snapshots, {"XNAS:MU": self.snapshots["XNAS:MU"].model_copy(deep=True)}):
            self.snapshots["XNAS:MU"].bars = self.snapshots["XNAS:MU"].bars[-3:]
            self.report("gap", value=990, session=date(2026, 11, 27))
        gap, = self.scan()
        failed = self.run_task(gap, OtherWindow())
        self.assertEqual(failed.status, "completed", failed.limitations)
        self.assertEqual(failed.metricChecks[0].status, "unavailable")
        self.assertFalse(auto.run_quality(self.store).followUps)
        self.report("restored", value=10, session=date(2026, 11, 30))
        next_task, = self.scan()
        self.assertIn("指标复测", next_task.origin.reason)
        analyst = RetestAnalyst(register=False)
        restored = self.run_task(next_task, analyst)
        self.assertEqual(restored.status, "completed", restored.limitations)
        self.assertEqual(restored.metricChecks[0].status, "changed")
        self.assertEqual(restored.metricChecks[0].sourceTaskId, source.id)
        self.assertIn("earlierCloseRef", analyst.requests[0]["metricCheck"])
        self.assertEqual(len(auto.run_quality(self.store).followUps), 1)

    def test_interim_news_without_a_mark_cannot_make_a_known_close_new_again(self):
        self.report("known", value=100)
        first, = self.scan()
        self.run_task(first)
        news = self.report("omitted", value=100, change_news=True)
        news.marks.clear()
        news.evidence = news.evidence[1:]
        with self.store.connect() as db:
            db.execute("UPDATE research_report SET data=? WHERE id=?", (news.model_dump_json(), news.id))
        intermediate, = self.scan()
        self.assertEqual(self.run_task(intermediate).status, "completed")
        returned = self.report("known", value=100, signal=True, change_news=True)
        returned.evidence[-1] = news.evidence[-1]
        with self.store.connect() as db:
            db.execute("UPDATE research_report SET data=? WHERE id=?", (returned.model_dump_json(), returned.id))
        self.assertFalse(self.scan())
        self.report("known", value=101)
        revised, = self.scan()
        self.assertEqual(revised.origin.newEvidenceIds, ["known"])

    def test_unobserved_fixed_target_can_close_when_the_original_series_returns(self):
        self.report("warmup")
        prices = {bar.sessionDate.day: bar.close for bar in self.snapshots["XNAS:MU"].bars
                  if (bar.sessionDate.year, bar.sessionDate.month) == (2026, 11)}
        self.report("start", value=prices[18], session=date(2026, 11, 18))
        first, = self.scan()
        initial = self.run_task(first, FixedHorizon())
        self.assertEqual(initial.tracking.condition.targetDate, date(2026, 11, 25))
        with patch.dict(self.snapshots, {"XNAS:MU": self.snapshots["XNAS:MU"].model_copy(deep=True)}):
            snapshot = self.snapshots["XNAS:MU"]
            anchor = next(bar for bar in snapshot.bars if bar.sessionDate == date(2026, 11, 18))
            anchor.close = anchor.high
            self.assertNotEqual(anchor.close, prices[18])
            self.report("gap", value=prices[27], session=date(2026, 11, 27))
        waiting, = self.scan()
        interim = self.run_task(waiting, FixedHorizon())
        self.assertEqual(interim.status, "completed", interim.limitations)
        self.assertEqual(interim.comparison.result, "unobserved")
        self.assertEqual(interim.tracking.condition, initial.tracking.condition)
        self.report("restored", value=prices[30], session=date(2026, 11, 30))
        queued, = self.scan()
        result = self.run_task(queued, FixedHorizon())
        self.assertEqual(result.status, "completed", result.limitations)
        observed = next(row for row in result.evidence if row.id == result.comparison.observedId)
        self.assertEqual((observed.eventDate, observed.value), (date(2026, 11, 25), prices[25]))
        self.assertEqual(len(auto.run_quality(self.store).followUps), 1)

    def test_loop_audit_counts_one_registration_and_detects_a_lost_follow_up(self):
        from scripts.check_research_loop import audit_loop

        self.report("start", value=100, session=date(2026, 11, 25))
        first, = self.scan()
        self.run_task(first, RetestAnalyst())
        self.report("start", value=100, session=date(2026, 11, 25), change_news=True)
        interim, = self.scan()
        task = self.run_task(interim, RetestAnalyst(register=False))
        reader = ResearchStore(self.path, read_only=True)
        self.addCleanup(reader.close)
        with self.assertRaises(ValueError):
            audit_loop(self.store)
        audit = audit_loop(reader)
        self.assertFalse(audit["issues"])
        self.assertEqual(audit["counts"]["metricRegistrations"], 1)
        self.assertEqual(audit["counts"]["metricCarryForwards"], 1)
        self.assertEqual(audit["latest"]["XNAS:MU"]["metric"]["sourceTaskId"], first.id)
        task.metricChecks.clear()
        self.store.save_agent_task(task)
        self.assertEqual(audit_loop(reader)["examples"], {"lost_metric": task.id})

    def test_report_changes_trigger_review_with_pinned_history_and_repair(self):
        report = self.report()
        task, = self.scan()
        self.assertEqual(task.origin.reportId, report.id)
        self.assertEqual(task.origin.trigger, "baseline")
        self.assertFalse(self.scan())
        analyst = Analyst(repair=True)
        result = self.run_task(task, analyst)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual([r.outcome for r in result.reviews], ["revise", "draft", "verified"])
        self.assertIn("correction", analyst.requests[2])
        self.assertIn("draft", analyst.requests[3])
        self.assertNotIn("private", json.dumps(analyst.requests))
        self.assertNotIn("portfolio", json.dumps(analyst.requests))
        self.assertEqual(result.evidence[0].url, report.evidence[0].url)
        calc = next(row for row in result.evidence if row.kind == "calculation")
        self.assertEqual(len(calc.calculation.inputEvidenceIds), 2)
        self.assertTrue(set(calc.calculation.inputEvidenceIds) <= {row.id for row in result.evidence})
        self.report()
        self.assertFalse(self.scan())
        self.report("updated")
        follow, = self.scan()
        self.assertEqual(follow.origin.previousTaskId, task.id)
        self.assertEqual(follow.origin.previousCheck, result.reading.nextChecks[0].text)
        revised = self.run_task(follow)
        self.assertEqual(revised.status, "completed", revised.limitations)
        self.assertEqual(revised.tracking.verdict, "supported")
        self.assertTrue({"base", "updated"} <= set(revised.reading.summary[0].evidenceIds))
        self.assertEqual(self.store.agent_task(task.id), result)
        self.assertEqual(auto.status(self.engine, self.now).tracked, 1)

    def test_specific_watch_waits_for_new_disclosure_and_deduplicates_removals(self):
        self.report()
        initial, = self.scan()
        self.run_task(initial, Analyst(watch="news"))
        self.report("second")
        self.assertFalse(self.scan())
        self.report("third", change_news=True)
        update, = self.scan()
        self.assertIn("article", update.origin.newEvidenceIds)
        self.run_task(update)
        self.report("third")
        self.assertFalse(self.scan())

    def test_concurrent_scans_coalesce_pending_and_resume_after_restart(self):
        self.report()
        with ThreadPoolExecutor(4) as pool:
            tasks = [task for result in pool.map(lambda _: self.scan(), range(4)) for task in result]
        first, = tasks
        self.report("b")
        self.assertFalse(self.scan())
        self.report("c")
        self.assertFalse(self.scan())
        self.run_task(first)
        self.store.close()
        self.engine.store = ResearchStore(self.path)
        self.addCleanup(self.engine.store.close)
        follow, = self.scan()
        self.assertEqual(follow.origin.newEvidenceIds, ["c"])
        self.assertEqual(follow.origin.previousTaskId, first.id)
        self.assertFalse(self.scan())

    def test_worker_recovers_from_connection_lookup_failure_without_claiming_or_losing_a_slot(self):
        self.report()
        pending, = self.scan()

        async def test():
            failed = asyncio.Event()

            def provider():
                if not failed.is_set():
                    failed.set()
                    raise RuntimeError("sensitive connection error")
                return self.engine.local_model

            manager = ResearchTaskManager(lambda: self.engine, lambda: self.markets, self.store,
                                           model_getter=provider, clock=lambda: self.now, max_concurrency=1)
            await manager.start()
            try:
                async with asyncio.timeout(6):
                    await failed.wait()
                    self.assertEqual((await manager.automation()).state, "degraded")
                    self.assertEqual(manager.get(pending.id).attempts, 0)
                    while (job := manager.get(pending.id)).status in ("queued", "running"):
                        await asyncio.sleep(0.025)
                    self.assertEqual((job.status, job.attempts, job.automaticRetries), ("completed", 1, 0))
                    self.assertEqual((await manager.automation()).state, "watching")
            finally:
                await manager.close()

        with self.assertLogs("backend.research_tasks", level="WARNING") as logs:
            asyncio.run(test())
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("sensitive", str(logs.output))

    def test_planner_finishes_the_backlog_before_it_dispatches_and_yields_between_batches(self):
        self.report()
        initial, = self.scan()
        self.run_task(initial)
        for index in range(auto.REPORT_BATCH + 2):
            last = self.report(f"version-{index}")
        self.assertIsNone(self.scan())
        self.assertFalse(self.store.agent_tasks(status="queued"))
        self.assertEqual(auto.status(self.engine, self.now).pending, 1)
        # Resume in a different process. Its worker may only see the final publication.
        self.engine.store = ResearchStore(self.path)
        self.addCleanup(self.engine.store.close)
        follow, = self.scan()
        self.assertEqual(follow.origin.reportId, last.id)
        self.assertEqual(follow.origin.previousTaskId, initial.id)
        self.assertFalse(self.scan())

    def test_empty_query_reopens_once_only_after_new_archive_contains_the_missing_window(self):
        class NeedWindow(Analyst):
            async def complete_json(self, system, payload):
                if not payload["toolResults"]:
                    return json.dumps(call("price_window", sessions=5))
                return json.dumps({"action": "insufficient", "limitations": ["缺少同期收盘价。"]})

        self.report(snapshot=False)
        task, = self.scan()
        failed = self.run_task(task, NeedWindow())
        self.assertEqual(failed.status, "needs_review")
        self.assertTrue(failed.waitingForEvidence)
        self.assertEqual(failed.steps[0].error, "no_fresh_snapshot")
        self.assertEqual(failed.rounds, 2)
        self.assertEqual([call.outcome for call in failed.modelCalls], ["tools", "insufficient"])
        self.report(snapshot=False)
        self.assertFalse(self.scan())
        report = self.report(snapshot=True)
        with ThreadPoolExecutor(3) as threads:
            recovered, = [job for rows in threads.map(lambda _: self.scan(), range(3)) for job in rows]
        self.assertFalse(self.engine.local_model.requests)
        self.assertEqual(recovered.origin.recovery.taskId, failed.id)
        self.assertEqual(recovered.origin.reportId, report.id)
        self.assertEqual(recovered.origin.recovery.arguments, {"sessions": 5})
        self.assertEqual(self.store.agent_task(task.id).retryBlocked, "superseded")
        completed = self.run_task(recovered)
        self.assertEqual(completed.status, "completed", completed.limitations)
        self.assertEqual([step.requestedBy for step in completed.steps], ["system"])
        self.assertIn("recoveredRefs", self.engine.local_model.requests[0])
        self.assertTrue(set(recovered.origin.recovery.evidenceIds).intersection(completed.reading.summary[0].evidenceIds))
        self.report(snapshot=True)
        self.assertFalse(self.scan())

    def test_recovery_rechecks_all_available_comparisons_and_rejects_a_changed_secondary_series(self):
        class EmptyHistory(Analyst):
            async def complete_json(self, system, payload):
                if not payload["toolResults"]:
                    tools = [call(name, sessions=5)["toolCalls"][0] for name in ("price_window", "risk_window")]
                    tools.append(call("volume_window")["toolCalls"][0])
                    return json.dumps({"action": "tools", "toolCalls": tools})
                return json.dumps({"action": "insufficient", "limitations": ["缺少同一期的价格和成交量。"]})

        class Recheck(Analyst):
            async def complete_json(self, system, payload):
                self.requests.append(payload)
                refs = [payload["triggerRefs"][0], *payload["recoveredRefs"]]
                refs.extend(row["refs"][0] for row in payload["additionalRecoveredRefs"])
                return json.dumps(final(refs, review=bool(payload.get("draft"))))

        self.report(snapshot=False)
        first, = self.scan()
        waiting = self.run_task(first, EmptyHistory())
        self.assertTrue(waiting.waitingForEvidence)
        self.report(snapshot=True)
        task, = self.scan()
        queries = task.origin.recovery.queries
        self.assertEqual([query.tool for query in queries], ["price_window", "risk_window", "volume_window"])
        self.assertEqual([len(query.evidenceIds) for query in queries], [1, 3, 1])
        self.assertEqual(queries[1].arguments, {"sessions": 5})
        changed = self.snapshots["XNAS:MU"].model_copy(deep=True)
        # Interior close affects risk but not the first query's endpoints.
        interior = changed.bars[-3]
        interior.close = interior.low if interior.close != interior.low else interior.high
        reader = Recheck()
        with patch.object(self.store, "report_snapshot", return_value=changed):
            executor = ResearchTaskExecutor(reader, ResearchToolRegistry(), self.engine, clock=self.engine.now)
            rejected = asyncio.run(executor.run(task.question, task_id=task.id, origin=task.origin))
        self.assertEqual(rejected.status, "needs_review")
        self.assertEqual(len(rejected.steps), 2)
        self.assertIn("版本", rejected.limitations[-1])
        self.assertFalse(reader.requests)
        done = self.run_task(task, reader)
        self.assertEqual(done.status, "completed", done.limitations)
        self.assertEqual([step.tool for step in done.steps], [query.tool for query in queries])
        self.assertTrue(all(step.requestedBy == "system" for step in done.steps))
        self.assertTrue(valid_finding(self.store.agent_task(done.id)))
        compact = next(t for t in self.store.agent_tasks(compact=True) if t.id == done.id)
        self.assertEqual((compact.status, compact.steps, compact.reviews, compact.evidence), ("completed", [], [], []))
        self.assertIsNone(compact.retryBlocked)
        latest = self.store.latest_agent_finding()
        self.assertEqual((latest.id, latest.steps, latest.reading), (done.id, [], done.reading))
        topics = auto.topic_page(self.store, "all", 1)
        self.assertEqual(topics.unverifiedOnPage, 0)
        self.assertEqual(topics.items[0].taskId, done.id)
        for field, value in (("fingerprint", "wrong"), ("arguments", {"sessions": 20}),
                             ("evidenceIds", [queries[0].evidenceIds[0]])):
            forged = done.model_copy(deep=True)
            setattr(forged.origin.recovery.additionalQueries[0], field, value)
            self.assertFalse(valid_finding(forged))
        self.report()
        self.assertFalse(self.scan())

    def test_blank_abstention_needs_a_specific_gap_before_it_can_be_reopened(self):
        class Empty(Analyst):
            async def complete_json(self, system, payload):
                if not payload["toolResults"]:
                    return json.dumps(call())
                return json.dumps({"action": "insufficient"})

        self.report(snapshot=False)
        task, = self.scan()
        result = self.run_task(task, Empty())
        self.assertFalse(result.waitingForEvidence)
        self.assertIsNone(result.reading)
        self.assertIn("limitations", result.reviews[-1].detail)

    def test_changed_trigger_version_is_not_sent_to_model(self):
        report = self.report()
        task, = self.scan()
        report.evidence[0].value += 1
        with self.store.connect() as db:
            db.execute("UPDATE research_report SET data=? WHERE id=?", (report.model_dump_json(), report.id))
        guarded = self.run_task(task)
        self.assertEqual(guarded.status, "needs_review")
        self.assertFalse(self.engine.local_model.requests)

    def test_scope_freshness_and_version_guards(self):
        report = self.report()
        self.assertFalse(auto.candidates(report, self.now, demo=False))
        self.assertFalse(auto.candidates(report, self.now + timedelta(days=3), demo=True))
        self.assertFalse(auto.candidates(report, self.now - timedelta(days=1), demo=True))
        mark = report.marks[0]
        mark.value += 1
        self.assertFalse(auto.candidates(report, self.now, demo=True))
        mark.value = report.evidence[0].value
        mark.asOf = self.now + timedelta(seconds=2)
        self.assertFalse(auto.candidates(report, self.now, demo=True))
        mark.asOf = self.now
        mark.status = "stale"
        self.assertFalse(auto.candidates(report, self.now, demo=True))
        mark.status = "fresh"
        report.evidence[0].observedAt = self.now + timedelta(hours=1)
        self.assertFalse(auto.candidates(report, self.now, demo=True))
        task, = self.scan()
        self.assertIsNone(prepare(self.store, task.origin, demo=False))
        missing = task.origin.model_copy(update={"evidenceIds": ["not-present"]})
        self.assertIsNone(prepare(self.store, missing, demo=True))

    def test_archive_only_tools_do_not_look_forward_or_accept_fabricated_citations(self):
        self.report()
        task, = self.scan()
        self.report("future")
        class Invalid(Analyst):
            async def complete_json(self, system, payload):
                self.requests.append(payload)
                if payload["round"] == 1:
                    return json.dumps(call("get_portfolio_risk"))
                if payload["round"] == 2:
                    return json.dumps(call("previous_observations"))
                return json.dumps(final(["E404"]))
        analyst = Invalid()
        result = self.run_task(task, analyst)
        self.assertEqual(result.steps[0].error, "unknown_tool")
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.reading)
        self.assertNotIn("future", {item.id for item in result.evidence})
        self.assertLessEqual(result.rounds, 5)

    def test_model_sees_the_per_turn_budget_and_an_empty_tool_list_when_exhausted(self):
        self.report()
        job, = self.scan()
        reader = Analyst()
        executor = ResearchTaskExecutor(reader, ResearchToolRegistry(), self.engine, clock=self.engine.now)
        result = asyncio.run(executor.run(job.question, task_id=job.id, origin=job.origin, max_tool_calls=1))
        self.assertEqual(result.status, "completed")
        self.assertEqual([row["maxToolsThisRound"] for row in reader.requests], [1, 0, 0])
        self.assertTrue(reader.requests[0]["tools"])
        self.assertFalse(reader.requests[-1]["tools"])

    def test_next_check_format_repair_never_echoes_untrusted_field_names_or_values(self):
        class PlainChecks(Analyst):
            def __init__(self):
                super().__init__()
                self.instructions = []

            async def complete_json(self, system, payload):
                self.instructions.append(system)
                result = json.loads(await super().complete_json(system, payload))
                if result["action"] == "final" and payload["round"] == 2:
                    result["reading"]["nextChecks"] = ["private-text", {"private-field": "x"}]
                    result["private-extra"] = "do not repeat"
                return json.dumps(result)

        self.report()
        task, = self.scan()
        model = PlainChecks()
        result = self.run_task(task, model)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual([row.outcome for row in result.reviews], ["revise", "draft", "verified"])
        hint = model.requests[2]["correction"]
        self.assertIn("reading.nextChecks", hint)
        self.assertIn("evidenceIds", hint)
        self.assertNotIn("private-", hint)
        self.assertNotIn("do not repeat", hint)
        self.assertEqual([row["stage"] for row in model.requests],
                         ["investigate", "analyze", "analyze", "challenge"])
        self.assertNotIn('"nextChecks"', model.instructions[0])
        self.assertEqual(model.requests[0]["nextAction"], "tools")
        self.assertEqual(model.requests[1]["toolResults"][0]["arguments"], {"sessions": 20})
        self.assertIn("finalTemplate", model.instructions[1])
        self.assertEqual(set(model.requests[1]["finalTemplate"]["reading"]["nextChecks"][0]), {"text", "evidenceIds"})
        self.assertNotIn("filing_comparison", model.instructions[0])
        self.assertNotIn("macro_window", model.instructions[0])
        self.assertEqual(model.requests[0]["maxToolsThisRound"], 4)
        self.assertGreater(model.requests[0]["remainingToolCalls"], 4)
        self.assertNotIn("previous.comparison", model.instructions[0])

    def test_excessive_raw_references_get_a_citation_hint_instead_of_a_string_hint(self):
        class ManyRefs(Analyst):
            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if payload["round"] == 2:
                    reply["reading"]["risks"][0]["evidenceIds"] = ["hidden-id"] * 21
                return json.dumps(reply)

        self.report()
        task, = self.scan()
        reader = ManyRefs()
        result = self.run_task(task, reader)
        self.assertEqual(result.status, "completed")
        hint = reader.requests[2]["correction"]
        self.assertIn("十二个", hint)
        self.assertNotIn("字符串", hint)
        self.assertNotIn("hidden-id", result.model_dump_json())

    def test_duplicate_tool_during_review_preserves_draft_and_comparisons_without_another_tool_execution(self):
        class Recheck(Analyst):
            async def complete_json(self, system, payload):
                reply = await super().complete_json(system, payload)
                if payload["round"] == 3:
                    original = payload["toolResults"][0]
                    return json.dumps(call(original["tool"], **original["arguments"]))
                return reply

        self.report()
        task, = self.scan()
        model = Recheck()
        result = self.run_task(task, model)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual([row.phase for row in result.modelCalls], ["analysis", "analysis", "challenge", "challenge"])
        self.assertEqual(result.toolCalls, 1)
        first, second = model.requests[-2:]
        self.assertEqual(first["draft"], second["draft"])
        self.assertEqual(first["measurements"], second["measurements"])
        self.assertIn("相同工具", second["correction"])

    def test_reviewer_cannot_approve_an_echo_by_swapping_references_or_punctuation(self):
        class Copy(Analyst):
            async def complete_json(self, system, payload):
                if draft := payload.get("draft"):
                    # Even a new headline and valid extra links do not make a new finding.
                    answer = json.loads(json.dumps(draft))
                    if payload.get("correction"):
                        reading = answer["reading"]
                        reading["headline"] = "已完成另一轮核查"
                        reading["risks"][0]["text"] = "单日价格 不能证实经营趋势！"
                        reading["risks"][0]["evidenceIds"] = ["E1", "E2"]
                        reading["nextChecks"][0]["text"] = "核对后续变化。"
                    return json.dumps(answer)
                return await super().complete_json(system, payload)

        self.report()
        task, = self.scan()
        result = self.run_task(task, Copy())
        self.assertEqual(result.status, "needs_review")
        self.assertEqual([call.outcome for call in result.modelCalls],
                         ["tools", "final", "invalid", "invalid", "invalid"])
        self.assertTrue(all("照抄" in item.detail for item in result.reviews if item.outcome != "draft"))
        self.assertIsNone(result.reading)
        self.assertIsNone(self.store.latest_agent_finding())

    def test_challenge_has_its_own_repair_attempts_and_remembers_only_safe_diagnostics(self):
        class Repairs(Analyst):
            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if payload["round"] in (2, 5):
                    reply["reading"]["summary"] = ["sensitive plain text"]
                if payload["round"] in (3, 6):
                    reply["reading"]["headline"] = "未经核对的变动 7%"
                return json.dumps(reply)

        self.report()
        task, = self.scan()
        reader = Repairs()
        result = self.run_task(task, reader)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual(result.rounds, 7)
        self.assertEqual([step.outcome for step in result.reviews],
                         ["revise", "revise", "draft", "revise", "revise", "verified"])
        for payload in (reader.requests[3], reader.requests[6]):
            self.assertIn("数值", payload["correction"])
            self.assertIn("summary", payload["earlierCorrections"][0])
        rewrite, challenge = reader.requests[3:5]
        self.assertEqual(rewrite["draftMode"], "directions_only")
        self.assertTrue(rewrite["computedReadings"])
        self.assertIn("path", rewrite["riskChoices"]["E2"])
        self.assertIn("planTemplate", rewrite)
        self.assertNotIn("planTemplate", challenge)
        self.assertEqual((rewrite["tools"], rewrite["maxToolsThisRound"]), ([], 0))
        self.assertGreater(challenge["maxToolsThisRound"], 0)
        self.assertTrue(challenge["tools"])
        self.assertNotIn("data", rewrite["toolResults"][0])
        self.assertTrue(all("value" not in row for row in rewrite["evidence"]))
        self.assertTrue(all("detail" not in row for row in rewrite["evidence"]))
        self.assertEqual([item["ref"] for item in rewrite["evidence"]], ["E1", "E2"])
        self.assertEqual([item["ref"] for item in challenge["evidence"]], ["E1", "E2", "E3", "E4"])
        self.assertEqual(rewrite["toolResults"][0]["evidenceRefs"], ["E2"])
        for request in reader.requests[4:]:
            self.assertNotIn("draftMode", request)
            self.assertEqual(reader.requests[1]["evidence"], request["evidence"])
            self.assertEqual(reader.requests[1]["toolResults"], request["toolResults"])
        self.assertNotIn("earlierCorrections", challenge)
        self.assertNotIn("correction", challenge)
        self.assertNotIn("sensitive plain text", json.dumps(reader.requests))
        self.assertNotIn("7%", result.model_dump_json())

    def test_omitted_daily_values_are_not_citable_during_a_qualitative_repair(self):
        class CitesHidden(Analyst):
            async def complete_json(self, system, payload):
                answer = json.loads(await super().complete_json(system, payload))
                if payload["round"] == 2:
                    answer["reading"]["headline"] = "声称价格上涨 90%"
                if payload.get("draftMode"):
                    hidden = self.requests[1]["toolResults"][0]["evidenceRefs"][-1]
                    answer["reading"]["risks"][0]["evidenceIds"] = [hidden]
                return json.dumps(answer)

        self.report()
        task, = self.scan()
        reader = CitesHidden()
        result = self.run_task(task, reader)
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.reading)
        self.assertIn("底层输入", result.reviews[-1].detail)
        self.assertTrue(all(call.phase == "analysis" for call in result.modelCalls))

    def test_early_insufficient_must_first_investigate_and_a_real_gap_stays_open(self):
        class Cautious(Analyst):
            async def complete_json(self, system, payload):
                if payload["round"] == 1:
                    return json.dumps({"action": "insufficient", "limitations": ["缺少对照。"]})
                return await super().complete_json(system, payload)

        class NoData(Analyst):
            async def complete_json(self, system, payload):
                return json.dumps({"action": "insufficient", "limitations": ["未找到合格的对照。"]})

        self.report()
        task, = self.scan()
        recovered = self.run_task(task, Cautious())
        self.assertEqual((recovered.status, recovered.rounds, recovered.toolCalls), ("completed", 4, 1))
        self.report("next")
        task, = self.scan()
        unresolved = self.run_task(task, NoData())
        self.assertEqual((unresolved.status, unresolved.rounds), ("needs_review", 2))
        self.assertIsNone(unresolved.reading)

    def test_repetitive_risks_and_disconnected_comparison_citations_cannot_pass_review(self):
        class Repeated(Analyst):
            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if reply["action"] == "final":
                    reply["reading"]["risks"] = reply["reading"]["summary"]
                return json.dumps(reply)

        class Disjoint(Analyst):
            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if reply["action"] == "final":
                    summary = reply["reading"]["summary"]
                    old = summary[0]["evidenceIds"].pop(1)
                    summary.append({"text": "旧报告的原始条件。", "evidenceIds": [old]})
                return json.dumps(reply)

        self.report()
        task, = self.scan()
        self.assertEqual(self.run_task(task, Repeated()).status, "needs_review")
        self.assertEqual(self.run_task(task).status, "completed")
        self.report("next")
        next_task, = self.scan()
        result = self.run_task(next_task, Disjoint())
        self.assertEqual(result.status, "needs_review")
        self.assertIn("同一条", result.limitations[-1])

    def test_autonomy_disabled_without_model_and_acp_requires_separate_consent(self):
        self.report()
        self.engine.automatic = False
        self.assertFalse(self.scan())
        self.engine.automatic = True
        self.engine.local_model = None
        self.assertFalse(self.scan())
        self.engine.acp_agent_model = Analyst()
        self.engine.acp_agent_model.executable = "test-adapter"
        self.engine.acp_agent_model.args = ("--offline",)
        self.assertFalse(self.scan())
        self.assertEqual(auto.status(self.engine, self.now).state, "acp_approval")
        route = auto.status(self.engine, self.now).policy.acpRoute
        auto.configure(self.engine, AgentAutomationPolicy(revision=0, paused=False, allowAcp=True, acpRoute=route))
        task, = self.scan()
        self.engine.acp_agent_model.args = ("--new-route",)
        changed = auto.status(self.engine, self.now)
        self.assertFalse(changed.policy.allowAcp)
        self.assertEqual(changed.state, "acp_approval")
        self.assertNotIn("--new-route", changed.model_dump_json())
        until = self.now + timedelta(minutes=1)
        self.assertIsNone(self.store.claim_next_agent_task("worker", self.now, until, "acp", changed.policy.acpRoute))
        with self.assertRaises(ResearchConflict):
            auto.configure(self.engine, AgentAutomationPolicy(revision=1, paused=False, allowAcp=True, acpRoute=route))
        auto.configure(self.engine, changed.policy.model_copy(update={"paused": True, "allowAcp": True}))
        self.assertIsNone(self.store.claim_next_agent_task("worker", self.now, until, "acp", changed.policy.acpRoute))
        auto.configure(self.engine, AgentAutomationPolicy(revision=2, paused=False, allowAcp=False))
        self.assertIsNone(self.store.claim_next_agent_task("worker", self.now, until, "acp", changed.policy.acpRoute))
        claimed, _ = self.store.claim_next_agent_task("worker", self.now, self.now + timedelta(minutes=1), "local_model")
        self.assertEqual(claimed.id, task.id)

    def test_lifespan_picks_up_report_without_browser_and_policy_is_versioned(self):
        self.env["RICHMAN_AGENT_ADMIN_TOKEN"] = "secret"
        report = self.report()
        with TestClient(self.app, client=("127.0.0.1", 1234), base_url="http://127.0.0.1:8000") as client:
            until = monotonic() + 5
            while monotonic() < until:
                states = self.store.agent_tasks()
                if states and states[0].status == "completed":
                    break
                sleep(.01)
            self.assertEqual([item.status for item in states], ["completed"])
            state = client.get(ROOT + "/tasks").json()["automation"]
            self.assertEqual(state["state"], "watching")
            self.assertEqual(state["lastReportId"], report.id)
            self.assertIsNone(state["tokenLimit"])
            self.assertEqual(state["completed"], 1)
            self.assertTrue(state["adminRequired"])
            edit = state["policy"] | {"paused": True}
            auth = LOCAL | {"X-Richman-Admin": "secret"}
            url = ROOT + "/automation"
            self.assertEqual(client.put(url, headers=LOCAL, json=edit).json()["detail"], "agent_admin_required")
            self.assertEqual(client.put(url, headers=auth | {"Sec-Fetch-Site": "cross-site"},
                                        json=edit).json()["detail"], "research_local_only")
            paused = client.put(url, headers=auth, json=edit).raise_for_status().json()
            self.assertEqual(paused["state"], "paused")
            self.assertEqual(client.put(url, headers=auth, json=edit).json()["detail"], "agent_automation_changed")
            self.report("paused")
            self.assertFalse(self.scan())
            self.assertEqual(len(self.store.agent_tasks()), 1)
        self.assertEqual(auto.status(self.engine, self.now).state, "paused")

    def test_approval_starts_actual_acp_subprocess_and_revocation_stops_future_work(self):
        self.report()
        args = ("-I", "-c", ADAPTER, json.dumps([call(), final(["E1", "E2"]), final(["E1", "E2"], review=True)]),
                "agent")
        self.engine.local_model = None
        self.engine.acp_agent_model = ACPResearchModel(sys.executable, args, timeout=4)
        self.engine.acp_agent_model.provider_env = GATEWAY
        with TestClient(self.app, client=("127.0.0.1", 1234), base_url="http://127.0.0.1:8000") as client:
            control = client.get(ROOT + "/tasks").json()["automation"]
            self.assertEqual(control["state"], "acp_approval")
            self.assertFalse(self.store.agent_tasks())
            edit = control["policy"] | {"allowAcp": True}
            consent = client.put(ROOT + "/automation", headers=LOCAL, json=edit).raise_for_status().json()
            task = self._wait_for(lambda t: t.status == "completed")
            self.assertEqual([c.phase for c in task.modelCalls], ["analysis", "analysis", "challenge"])
            for entry in task.modelCalls:
                self.assertEqual((entry.reportedModel, entry.inputTokens, entry.outputTokens, entry.estimatedUsd),
                                 ("local/fixture", 40, 11, .004))
            self.assertNotIn("NEVER_SAVE", task.model_dump_json())
            edit = consent["policy"] | {"allowAcp": False}
            revoked = client.put(ROOT + "/automation", headers=LOCAL, json=edit).raise_for_status().json()
            self.assertEqual(revoked["state"], "acp_approval")
            self.report("subsequent")
            self.assertFalse(self.scan())
            self.assertEqual(len(self.store.agent_tasks()), 1)

    def test_revocation_after_the_first_prompt_blocks_further_automatic_acp_calls(self):
        self.report()
        engine = self.engine
        engine.local_model = None

        class Revoked(Analyst):
            async def complete_json(self, system, payload):
                if not self.requests:
                    policy = auto.status(engine, NOW).policy
                    auto.configure(engine, policy.model_copy(update={"allowAcp": False}))
                return await super().complete_json(system, payload)

        adapter = engine.acp_agent_model = Revoked()
        policy = auto.status(engine, self.now).policy
        auto.configure(engine, policy.model_copy(update={"allowAcp": True}))
        with TestClient(self.app):
            task = self._wait_for(lambda state: state.status == "needs_review")
            self.assertIn("授权已变化", task.limitations[-1])
            self.assertEqual(len(adapter.requests), 1)
            self.assertEqual(len(task.modelCalls), 1)
            self.assertIsNone(task.reading)

    def test_local_container_proxy_requires_verified_admin_and_exact_browser_origin(self):
        self.engine.automatic = False
        url = ROOT + "/automation"
        edit = {"revision": 0, "paused": True, "allowAcp": False}
        same = LOCAL | {"Sec-Fetch-Site": "same-origin"}
        auth = same | {"X-Richman-Admin": "fixture"}
        with TestClient(self.app, client=("172.18.0.4", 1234), base_url=LOCAL["Origin"]) as client:
            self.assertEqual(client.put(url, headers=auth, json=edit).status_code, 403)
            self.env["RICHMAN_AGENT_LOCAL_PROXY"] = "1"
            self.assertEqual(client.put(url, headers=same, json=edit).status_code, 403)
            self.env["RICHMAN_AGENT_ADMIN_TOKEN"] = "fixture"
            self.assertEqual(client.put(url, headers=same, json=edit).status_code, 403)
            for override in ({"Origin": "http://localhost:5173"}, {"Origin": "http://example.org"},
                             {"Sec-Fetch-Site": "cross-site"}, {"Origin": ""}, {"X-Richman-Action": ""}):
                self.assertEqual(client.put(url, headers=auth | override, json=edit).status_code, 403)
            self.assertEqual(client.put(url, headers=auth, json=edit).raise_for_status().json()["state"], "paused")

    def test_fresh_database_bootstrap_to_verified_findings_without_submission(self):
        with TestClient(self.app):
            until = monotonic() + 7
            while monotonic() < until:
                states = self.store.agent_tasks()
                if any(item.status == "completed" for item in states):
                    break
                sleep(.02)
            self.assertTrue(any(item.status == "completed" for item in states),
                            [(item.status, item.limitations) for item in states])
            self.assertTrue(all(item.origin.reportId == self.store.latest().id for item in states))
            self.assertNotIn("get_instrument_overview", json.dumps(self.engine.local_model.requests))
            self.assertEqual(len({item.origin.topic for item in states}), len(states))

    def test_same_id_correction_preserves_both_versions_and_requires_the_changed_quote(self):
        self.report(value=100)
        first, = self.scan()
        self.run_task(first)
        self.report(value=100)
        self.assertFalse(self.scan())
        self.report(value=101)
        corrected, = self.scan()
        self.assertEqual(corrected.origin.newEvidenceIds, ["base"])
        self.assertEqual(corrected.origin.focusEvidenceIds, ["base"])
        result = self.run_task(corrected)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual([item.value for item in result.evidence[:2]], [101, 100])
        self.assertEqual(len({item.id for item in result.evidence[:2]}), 2)
        self.assertEqual(self.store.agent_task(first.id).evidence[0].value, 100)

    def test_correction_back_to_an_earlier_value_is_checked_once_against_the_latest_publication(self):
        history = []
        for value in (100, 101, 100, 101):
            self.report(value=value)
            with ThreadPoolExecutor(3) as workers:
                task, = [entry for jobs in workers.map(lambda _: self.scan(), range(3)) for entry in jobs]
            if history:
                self.assertEqual(task.origin.previousTaskId, history[-1].id)
                self.assertEqual(task.origin.newEvidenceIds, ["base"])
            done = self.run_task(task)
            self.assertEqual(done.status, "completed", done.limitations)
            self.assertEqual(done.evidence[0].value, value)
            history.append(done)
            self.report(value=value)
            self.assertFalse(self.scan())
        self.report(value=100)
        cancelled, = self.scan()
        self.store.save_agent_task(cancelled.model_copy(update={"status": "cancelled"}))
        self.report(value=100)
        self.assertFalse(self.scan())
        self.assertEqual(self.store.agent_task(history[0].id).evidence[0].value, 100)

    def test_many_announcements_keep_the_current_close_and_most_recent_disclosures(self):
        report = self.report(change_news=True)
        article = report.evidence.pop()
        for age in range(25, 0, -1):
            report.evidence.append(article.model_copy(update={
                "id": f"release{age}", "publishedAt": self.now - timedelta(minutes=age),
            }))
        topic, = auto.candidates(report, self.now, demo=True)
        fields = json.loads(topic[-1])
        self.assertEqual(len(fields), auto.TRIGGERS_PER_TOPIC)
        self.assertIn("base", fields)
        self.assertIn("release1", fields)
        self.assertNotIn("release25", fields)

    def test_distinct_historical_revisions_survive_id_reuse_without_double_counting_seeded_prices(self):
        self.report(value=98)
        self.report(value=99)
        self.report("fresh-id", value=99)
        self.report(value=100)
        first, = self.scan()
        self.run_task(first)
        self.report(value=101)
        current, = self.scan()
        result = prepare(self.store, current.origin, demo=True)
        context = type("Context", (), {"scopes": frozenset({"public"})})()
        rows = result.registry.call("previous_observations", {}, context)
        self.assertEqual(rows.status, "ok")
        combined = [*result.current, *result.previous, *rows.evidence]
        self.assertEqual([row.value for row in combined[:4]], [101, 100, 99, 98])
        self.assertEqual(len({row.id for row in combined}), len(combined))
        self.assertEqual(rows, result.registry.call("previous_observations", {}, context))

    def test_old_signal_cannot_displace_new_announcement_or_override_watch(self):
        self.report(signal=True)
        first, = self.scan()
        self.assertEqual(first.origin.trigger, "signal")
        self.run_task(first, Analyst(watch="news"))
        self.report(signal=True, change_news=True)
        changed, = self.scan()
        self.assertEqual(changed.origin.focusEvidenceIds, ["article"])
        self.assertEqual(changed.priority, 55)
        self.assertNotIn("价格异动", changed.origin.reason)
        self.assertEqual(self.run_task(changed).status, "completed")

    def test_planner_retires_stale_queue_without_consuming_a_retry_or_losing_the_next_report(self):
        self.report()
        task, = self.scan()
        self.store.save_agent_task(task, available_at=self.now + timedelta(days=4))
        self.now += timedelta(hours=48)
        self.assertFalse(self.scan())
        self.assertEqual(self.store.agent_task(task.id).status, "queued")
        self.now += timedelta(microseconds=1)
        self.assertFalse(self.scan())
        stale = self.store.agent_task(task.id)
        self.assertEqual((stale.status, stale.retryBlocked, stale.attempts), ("cancelled", "expired", 0))
        self.assertIsNone(stale.nextRetryAt)
        self.assertEqual(stale.origin, task.origin)
        self.assertIsNone(auto.run_quality(self.store))
        self.assertEqual(auto.status(self.engine, self.now).active, 0)
        self.assertIn("超过 48 小时", auto.topic_page(self.store, "all", 1).items[0].issue)
        # A new report can legitimately contain the same still-current observation.
        report = self.report()
        fresh, = self.scan()
        self.assertEqual(fresh.origin.reportId, report.id)
        self.assertNotEqual(fresh.id, task.id)
        self.assertEqual(self.store.agent_task(task.id).retryBlocked, "expired")
        self.assertFalse(self.scan())
        self.assertFalse(self.engine.local_model.requests)

    def test_worker_skips_stale_automatic_work_without_touching_manual_tasks(self):
        self.report(signal=True)
        task, = self.scan()
        request = AgentTaskRequest(question="手动研究", priority=1)
        manual = AgentTaskResult(id="manual", createdAt=self.now, status="queued", question=request.question,
                                 priority=request.priority, rounds=0, toolCalls=0)
        self.store.save_agent_task(manual, request)
        self.now += timedelta(hours=49)
        claimed, _ = self.store.claim_next_agent_task("one", self.now, self.now + timedelta(minutes=1), "local_model")
        self.assertEqual(claimed.id, "manual")
        stale = self.store.agent_task(task.id)
        self.assertEqual((stale.status, stale.retryBlocked, stale.attempts), ("cancelled", "expired", 0))
        self.assertFalse(self.engine.local_model.requests)

    def test_old_paused_job_is_reviewed_without_a_model_call(self):
        self.report()
        task, = self.scan()
        self.now += timedelta(hours=49)
        result = self.run_task(task)
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(auto.status(self.engine, self.now).state, "waiting_report")
        self.assertIn("过期", result.limitations[-1])
        self.assertFalse(self.engine.local_model.requests)

    def test_corruption_after_dispatch_and_expired_investigation_cannot_reach_the_model(self):
        report = self.report()
        task, = self.scan()
        with self.store.connect() as db:
            db.execute("UPDATE research_report SET data='{}' WHERE id=?", (report.id,))
        result = self.run_task(task)
        self.assertEqual(result.status, "needs_review")
        self.assertIn("无法解析", result.limitations[-1])
        executor = ResearchTaskExecutor(self.engine.local_model, ResearchToolRegistry(), self.engine,
                                        clock=self.engine.now, timeout_seconds=0)
        result = asyncio.run(executor.run(task.question, origin=task.origin))
        self.assertEqual(result.status, "needs_review")
        self.assertIn("超时", result.limitations[-1])
        self.assertFalse(self.engine.local_model.requests)

    def _wait_for(self, predicate):
        until = monotonic() + 5
        while monotonic() < until:
            states = self.store.agent_tasks()
            if states and predicate(states[0]):
                return states[0]
            sleep(.015)
        self.fail(f"Unexpected task state: {[(s.status, s.limitations) for s in states]}")

    def _chat_model(self, server):
        self.engine.local_model = LocalResearchModel(
            f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "fake-chat", api_key="isolated-loopback",
        )

    def test_current_rules_annotate_only_the_http_detail_and_leave_the_old_finding_intact(self):
        class HistoricAnalyst(RetestAnalyst):
            async def complete_json(self, system, payload):
                answer = json.loads(await super().complete_json(system, payload))
                if "reading" in answer:
                    answer["reading"]["headline"] = "MU短线反弹"
                return json.dumps(answer)

        self.report("first", value=1100, session=date(2026, 11, 25))
        task, = self.scan()
        # Simulate the original release before explicit price windows were required.
        with patch("backend.research_agent_quality.window_issue", return_value=None):
            historical = self.run_task(task, HistoricAnalyst())
        self.assertEqual(historical.status, "completed", historical.limitations)
        self.engine.automatic = False
        with TestClient(self.app) as client:
            detail = client.get(ROOT + f"/tasks/{task.id}").raise_for_status().json()
            self.assertEqual(detail["reading"]["headline"], "MU短线反弹")
            self.assertIn("没有明确区间", detail["archiveWarnings"][0])
            self.assertIn("标题", detail["archiveWarnings"][0])
            correction, = detail["archiveCorrections"]
            self.assertEqual(correction["locations"], ["标题"])
            self.assertIn("近5期", correction["text"])
            self.assertNotIn("短线", correction["text"])
            self.assertTrue(set(correction["evidenceIds"]) <= set(historical.reading.summary[0].evidenceIds))
            stream = client.get(ROOT + f"/tasks/{task.id}/events").raise_for_status()
            self.assertEqual(json.loads(stream.text.split("data: ")[1]), detail)
            self.assertEqual(self.store.agent_task(task.id).model_dump(mode="json"), historical.model_dump(mode="json"))
            from backend.research_agent_archive import read_agent_result
            self.assertIsNone(read_agent_result(json.dumps(detail), task.id, "completed",
                                                topic=task.origin.topic, report_id=task.origin.reportId))
            detail.pop("archiveWarnings")
            self.assertIsNone(read_agent_result(json.dumps(detail), task.id, "completed",
                                                topic=task.origin.topic, report_id=task.origin.reportId))
        self.engine.automatic = True
        self.report("later", value=1090, session=date(2026, 11, 27))
        follow, = self.scan()
        follow.origin.previousHeadline = "排队时复制的错误标题"
        follow.origin.previousCheck = "排队时复制的错误检查条件"
        checked = prepare(self.store, follow.origin, demo=True)
        self.assertEqual(checked.previous_headline, correction["text"])
        self.assertEqual(checked.previous_check, historical.reading.nextChecks[0].text)

    def test_autonomous_http_research_and_challenge_omit_generation_limits(self):
        self.report()
        replies = [call(), final(["E1", "E2"]), final(["E1", "E2"], review=True)]
        messages = [json.loads(completion(json.dumps(reply))) for reply in replies]
        messages[0].update(model="local/actual-model", usage={"prompt_tokens": 400, "completion_tokens": 18,
                           "prompt_tokens_details": {"cached_tokens": 32}, "provider_notes": "do-not-archive"})
        messages[1].update(model="isolated-loopback", usage={"prompt_tokens": False, "completion_tokens": -10})
        with model_server(*[(200, json.dumps(message).encode()) for message in messages]) as server:
            self._chat_model(server)
            with TestClient(self.app) as client:
                completed = self._wait_for(lambda t: t.status == "completed")
                task = client.get(ROOT + f"/tasks/{completed.id}").raise_for_status().json()
                self.assertEqual(task["reading"]["summary"][0]["evidenceIds"][0], "base")
                self.assertEqual([row["outcome"] for row in task["reviews"]], ["draft", "verified"])
                self.assertNotIn("isolated-loopback", json.dumps(task))
                self.assertNotIn("do-not-archive", json.dumps(task))
                first, second, last_call = task["modelCalls"]
                self.assertEqual((first["reportedModel"], first["inputTokens"], first["outputTokens"],
                                  first["cacheReadTokens"]), ("local/actual-model", 400, 18, 32))
                self.assertIsNone(first["estimatedUsd"])
                self.assertIsNone(second["reportedModel"])
                self.assertIsNone(second["inputTokens"])
                self.assertIsNone(second["outputTokens"])
                self.assertEqual(last_call["phase"], "challenge")
                self.assertEqual(last_call["outcome"], "final")
                self.assertFalse(self.store.agent_tasks(compact=True)[0].modelCalls)
            self.assertEqual(len(server.requests), 3)
            for path, auth, body in server.requests:
                self.assertEqual(path, "/v1/chat/completions")
                self.assertEqual(auth, "Bearer isolated-loopback")
                self.assertFalse({"max_tokens", "max_completion_tokens", "max_output_tokens"}.intersection(body))
                self.assertNotIn("private", json.dumps(body))
                self.assertNotIn("isolated-loopback", json.dumps(body))
            last = json.loads(server.requests[-1][2]["messages"][-1]["content"])
            self.assertEqual(last["draft"]["reading"]["summary"][0]["evidenceIds"], ["E1", "E2"])
            self.assertIn("formula", last["evidence"][1])

    def test_context_rejection_preserves_every_row_and_draft_without_repeating_tools_or_throttling_peers(self):
        self.report()
        question = (200, completion(json.dumps(call("risk_window", sessions=60))))
        reply = (200, completion(json.dumps(final(["E1", "E2"]))))
        context = (400, b'{"error":{"code":"context_length_exceeded","message":"sensitive-original-input"}}')
        reviewed = (200, completion(json.dumps(final(["E1", "E2"], review=True))))
        with model_server(question, reply, context, reviewed) as server:
            self._chat_model(server)
            with TestClient(self.app):
                task = self._wait_for(lambda task: task.status == "completed")
                self.assertIsNone(auto.status(self.engine, self.now).blockedUntil)
                self.assertEqual(task.attempts, 1)
                self.assertEqual([row.outcome for row in task.reviews], ["draft", "revise", "verified"])
                self.assertEqual(task.modelCalls[2].httpStatus, 400)
                self.assertEqual(task.modelCalls[3].phase, "challenge")
                self.assertEqual(task.toolCalls, 1)
                self.assertNotIn("sensitive-original-input", task.model_dump_json())
            self.assertEqual(len(server.requests), 4)
            before, after = (data["messages"] for _, _, data in server.requests[-2:])
            self.assertIn("evidenceTables", after[0]["content"])
            self.assertLess(len(after[1]["content"]), len(before[1]["content"]) * .75)
            original, compact = (json.loads(messages[1]["content"]) for messages in (before, after))
            self.assertEqual(original["draft"], compact["draft"])
            self.assertLess(list(compact).index("evidenceTables"), list(compact).index("auditTemplate"))
            self.assertEqual(original["researchQuestion"], task.question)
            self.assertEqual(original["toolResults"], compact["toolResults"])
            rebuilt = {row["ref"]: row for row in compact["evidence"]}
            self.assertIn("E1", rebuilt)
            for table in compact["evidenceTables"]:
                for values in table["rows"]:
                    row = {**table["common"], **dict(zip(table["columns"], values, strict=True))}
                    self.assertNotIn(row["ref"], rebuilt)
                    rebuilt[row["ref"]] = row
            self.assertEqual(rebuilt, {row["ref"]: row for row in original["evidence"]})
            self.assertFalse(any("max_tokens" in body for _, _, body in server.requests))

    def test_request_specific_limits_stop_once_and_never_cool_other_research(self):
        self.report()
        question = (200, completion(json.dumps(call("risk_window", sessions=20))))
        context = (422, b'{"error":{"type":"prompt_too_long","message":"private-422"}}')
        with model_server(question, context, (413, b"access-key"), (413, b"request-only")) as server:
            self._chat_model(server)
            task, = self.scan()
            failed = self.run_task(task)
            self.assertEqual(failed.status, "needs_review")
            self.assertEqual(len(server.requests), 3)
            self.assertIn("更长输入", failed.limitations[-1])
            self.assertNotIn("private-422", failed.model_dump_json())
            self.assertNotIn("access-key", failed.model_dump_json())
            self.store.record_model_failure(self.engine.local_model, self.now, ModelReadError("http_error", 413))
            self.assertIsNone(self.store.model_cooldown(self.engine.local_model, self.now))
            fresh = self.run_task(task)
            self.assertEqual(fresh.status, "needs_review")
            self.assertEqual(len(server.requests), 4)
            self.assertNotIn("request-only", fresh.model_dump_json())

    def test_only_explicit_size_codes_count_as_context_errors(self):
        with model_server((400, b'{"error":{"message":"context_length_exceeded"}}'),
                          (400, b'{"error":{"code":"prompt_too_long","code":"unknown"}}')) as server:
            self._chat_model(server)
            for _ in range(2):
                with self.assertRaises(ModelReadError) as caught:
                    asyncio.run(self.engine.local_model.complete_json("test", {}))
                self.assertFalse(caught.exception.context_exceeded)
                self.assertEqual(caught.exception.http_status, 400)

    def test_bootstrap_cooldown_preserves_the_rule_report_and_holds_related_model_jobs(self):
        with model_server((429, b"private-body", {"Retry-After": "240"}), (200, completion("{}"))) as server:
            self._chat_model(server)
            report = asyncio.run(self.engine.run("close", self.markets, bootstrap=True))
            self.assertEqual(report.method, "rules")
            self.assertEqual(report.modelDiagnostic.httpStatus, 429)
            self.assertEqual(report.modelDiagnostic.cooldown.reason, "rate_limit")
            self.assertEqual(report.modelDiagnostic.cooldown.until, self.now + timedelta(seconds=240))
            self.assertEqual(self.store.report(report.id).modelDiagnostic, report.modelDiagnostic)
            self.assertNotIn("private-body", report.model_dump_json())
            self.assertTrue(self.scan())
            service = auto.service_id(self.engine.local_model)
            self.assertIsNone(self.store.claim_next_agent_task("other", self.now, self.now + timedelta(minutes=1),
                                                               "local_model", service, 2))
            _, diagnostic = asyncio.run(self.engine._synthesize(report.evidence, "核实", background=True))
            self.assertEqual(diagnostic.status, "busy")
            self.assertEqual(diagnostic.cooldown, report.modelDiagnostic.cooldown)
            self.assertIsNone(diagnostic.httpStatus)
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(auto.status(self.engine, self.now).blockedUntil, self.now + timedelta(seconds=240))
            self.store.record_model_failure(self.engine.local_model, self.now, ModelReadError("timeout"))
            self.assertEqual(auto.status(self.engine, self.now).blockedReason, "rate_limit")
            self.now += timedelta(seconds=241)
            _, diagnostic = asyncio.run(self.engine._synthesize(report.evidence, "核实", background=True))
            self.assertEqual(diagnostic.status, "invalid_output")
            self.assertIsNone(diagnostic.cooldown)
            self.assertEqual(self.store.report(report.id).modelDiagnostic.cooldown.reason, "rate_limit")
            self.assertEqual(len(server.requests), 2)
            self.assertIsNone(self.store.model_cooldown(self.engine.local_model, self.now))
            self.assertIsNotNone(self.store.claim_next_agent_task("other", self.now, self.now + timedelta(minutes=1),
                                                                  "local_model", service, 2))

    def test_multi_day_limit_keeps_expiring_candidates_replaceable_without_blocking_fresh_reports(self):
        first = self.report("first")
        until = self.now + timedelta(days=4)
        self.store.record_model_failure(self.engine.local_model, self.now,
                                        ModelReadError("http_error", 429, 4 * 86400))
        self.assertEqual(self.scan(), [])
        held = auto.status(self.engine, self.now)
        self.assertEqual((held.lastReportId, held.pending, held.active, held.blockedUntil), (first.id, 1, 0, until))
        second = self.report("newer", value=123.45)
        self.assertEqual(self.scan(), [])
        held = auto.status(self.engine, self.now)
        self.assertEqual((held.lastReportId, held.pending, held.active), (second.id, 1, 0))
        with self.store.connect() as db:
            origin, = db.execute("SELECT origin FROM research_agent_pending").fetchone()
            self.assertEqual(json.loads(origin)["reportId"], second.id)
        self.now = until
        self.assertEqual(self.scan(), [])
        self.assertEqual(auto.status(self.engine, self.now).pending, 0)
        self.assertEqual(self.store.agent_tasks(), [])
        del self.base
        latest = self.report("after-reset", value=124.0)
        task, = self.scan()
        self.assertEqual(task.origin.reportId, latest.id)
        self.assertEqual(self.scan(), [])

    def test_limit_observed_by_a_peer_mid_investigation_releases_the_slot_without_a_retry(self):
        self.report()
        store = self.store
        until = self.now + timedelta(minutes=2)

        class RateLimited(Analyst):
            async def complete_json(self, system, payload):
                if not self.requests:
                    with store.connect() as db:
                        db.execute("INSERT INTO research_agent_backoff(service,until,reason) VALUES(?,?,?)",
                                   (auto.service_id(self), until.isoformat(timespec="microseconds"), "rate_limit"))
                return await super().complete_json(system, payload)

        model = self.engine.local_model = RateLimited()
        with TestClient(self.app) as client:
            deferred = self._wait_for(lambda task: task.status == "queued" and task.nextRetryAt)
            self.assertEqual((deferred.nextRetryAt, deferred.automaticRetries), (until, 0))
            self.assertEqual(len(model.requests), 1)
            self.assertEqual(len(deferred.modelCalls), 1)
            self.assertEqual(client.get(ROOT + "/tasks").json()["metrics"]["activeWorkers"], 0)
            self.now = until + timedelta(seconds=1)
            result = self._wait_for(lambda task: task.status == "completed")
            self.assertEqual((result.id, result.attempts, result.automaticRetries), (deferred.id, 2, 0))
            self.assertEqual([row.attempt for row in result.modelCalls], [1, 2, 2, 2])

    def test_key_rotation_blocks_the_old_client_without_storing_secrets_or_changing_service_identity(self):
        self.report()
        engine = self.engine

        class Rotated(Analyst):
            api_key = "dummy-before"

            async def complete_json(self, system, payload):
                replacement = Rotated()
                replacement.api_key = "dummy-after"
                engine.local_model = replacement
                return await super().complete_json(system, payload)

        model = engine.local_model = Rotated()
        with TestClient(self.app):
            result = self._wait_for(lambda task: task.status == "needs_review")
            self.assertEqual(len(model.requests), 1)
            self.assertFalse(engine.local_model.requests)
            self.assertEqual(auto.service_id(model), auto.service_id(engine.local_model))
            self.assertIn("授权已变化", result.limitations[-1])
            self.assertNotIn("dummy-", result.model_dump_json())

    def test_parallel_connections_share_a_single_lease_capacity_and_recover_expired_slots(self):
        request = AgentTaskRequest(question="研究")
        for index in range(12):
            state = AgentTaskResult(id=f"job-{index}", createdAt=NOW, question=request.question,
                                    rounds=0, toolCalls=0, status="queued")
            self.store.save_agent_task(state, request)

        def claim(index):
            return self.store.claim_next_agent_task(str(index), NOW, NOW + timedelta(seconds=10), max_running=2)

        with ThreadPoolExecutor(6) as pool:
            claimed = [pair[0] for pair in pool.map(claim, range(12)) if pair]
        self.assertEqual(len({task.id for task in claimed}), 2)
        self.assertEqual(len(self.store.agent_tasks(status="running")), 2)
        after = NOW + timedelta(seconds=11)
        state, _ = self.store.claim_next_agent_task("new", after, after + timedelta(minutes=1), max_running=2)
        self.assertEqual(len(self.store.agent_tasks(status="running")), 1)
        self.assertEqual(state.attempts, 2)
        self.assertEqual(state.automaticRetries, 0)

    def test_authorization_failure_is_not_retried_or_leaked_across_workers(self):
        self.report()
        with model_server((401, b"not-for-logs")) as server:
            self._chat_model(server)
            with TestClient(self.app) as client:
                task = self._wait_for(lambda t: t.status == "failed")
                self.assertFalse(task.failure.retryable)
                self.assertEqual(task.attempts, 1)
                self.assertNotIn("not-for-logs", task.model_dump_json())
                state = client.get(ROOT + "/tasks").json()["automation"]
                self.assertEqual(state["state"], "cooldown")
                self.assertEqual(state["blockedReason"], "credentials")
                self.report("during-outage")
                pending, = self.scan()
                until = self.now + timedelta(minutes=1)
                self.assertIsNone(self.store.claim_next_agent_task(
                    "another", self.now, until, "local_model", auto.service_id(self.engine.local_model),
                ))
                self.assertEqual(self.store.agent_task(pending.id).status, "queued")
            self.assertEqual(len(server.requests), 1)

    def test_reviewer_rate_limit_only_holds_tasks_requiring_that_model_and_recovers(self):
        self.report()

        def response(body, reported):
            data = json.loads(completion(json.dumps(body))) | {"model": reported}
            return 200, json.dumps(data).encode()

        research = [response(call(), "analyst-v1"), response(final(["E1", "E2"]), "analyst-v1")]
        with model_server(*research, (429, b"busy", {"Retry-After": "83"}), *research,
                          response(final(["E1", "E2"], review=True), "judge-v1")) as server:
            self._chat_model(server)
            model = self.engine.local_model
            model.review_name = "judge"
            with TestClient(self.app) as client:
                pending = self._wait_for(lambda task: task.status == "queued" and task.nextRetryAt)
                until = self.now + timedelta(seconds=83)
                self.assertEqual(pending.nextRetryAt, until)
                self.assertEqual(pending.modelCalls[-1].phase, "challenge")
                self.assertEqual(pending.modelCalls[-1].httpStatus, 429)
                state = client.get(ROOT + "/tasks").raise_for_status().json()["automation"]
                self.assertEqual((state["blockedPhase"], state["blockedReason"]), ("challenge", "rate_limit"))
                self.assertIsNone(self.store.model_cooldown(model, self.now))
                self.assertEqual(self.store.model_cooldown(LocalResearchModel(model.url, "judge"), self.now), until)
                self.now = until + timedelta(seconds=1)
                result = self._wait_for(lambda task: task.status == "completed")
                self.assertEqual(result.id, pending.id)
                self.assertEqual(result.automaticRetries, 1)
                self.assertEqual([c.requestedModel for c in result.modelCalls], ["fake-chat", "fake-chat", "judge"] * 2)
                self.assertEqual(client.get(ROOT + "/tasks").json()["automation"]["blockedPhase"], None)

    def test_worker_claim_checks_both_services_and_rotating_the_reviewer_does_not_bypass_primary_limit(self):
        self.report()
        model = self.engine.local_model = LocalResearchModel("https://example.invalid", "author", review_name="judge")
        self.scan()
        reviewer = LocalResearchModel(model.url, "judge")
        self.store.record_model_failure(reviewer, self.now, ModelReadError("http_error", 429, 90))
        until = self.now + timedelta(seconds=120)

        def claim():
            return self.store.claim_next_agent_task("worker", self.now, until, "local_model",
                                                    auto.service_id(model), 1, auto.service_id(model, reviewer=True))

        self.assertIsNone(claim())
        self.store.record_model_failure(model, self.now, ModelReadError("http_error", 429, 60))
        model.review_name = "another"
        self.assertEqual(auto.status(self.engine, self.now).blockedPhase, "analysis")
        self.assertIsNone(claim())
        self.now += timedelta(seconds=61)
        self.assertIsNotNone(claim())

    def test_reviewer_rotation_blocks_existing_assignment_before_the_next_request(self):
        self.report()
        engine = self.engine

        class Rotated(Analyst):
            review_name = "original"

            async def complete_json(self, system, payload):
                engine.local_model = Rotated()
                engine.local_model.review_name = "other"
                return await super().complete_json(system, payload)

        model = engine.local_model = Rotated()
        with TestClient(self.app):
            result = self._wait_for(lambda task: task.status == "needs_review")
            self.assertEqual(len(model.requests), 1)
            self.assertFalse(engine.local_model.requests)
            self.assertIn("授权已变化", result.limitations[-1])

    def test_rate_limit_is_persisted_and_the_same_task_resumes_at_retry_after(self):
        self.report()
        replies = [call(), final(["E1", "E2"]), final(["E1", "E2"], review=True)]
        with model_server((429, b"busy", {"Retry-After": "91"}),
                          *[(200, completion(json.dumps(reply))) for reply in replies]) as server:
            self._chat_model(server)
            with TestClient(self.app) as client:
                pending = self._wait_for(lambda t: t.status == "queued" and t.nextRetryAt)
                self.assertEqual(pending.nextRetryAt, self.now + timedelta(seconds=91))
                self.assertEqual(pending.failure.code, "rate_limit")
                self.assertEqual(client.get(ROOT + "/tasks").json()["automation"]["state"], "cooldown")
                self.now += timedelta(seconds=92)
                recovered = self._wait_for(lambda t: t.status == "completed")
                self.assertEqual(recovered.id, pending.id)
                self.assertIsNone(recovered.failure)
                self.assertEqual(recovered.attempts, 2)
                self.assertNotIn("等待自动重试", str(recovered.limitations))
                self.assertEqual([(call.attempt, call.round, call.outcome) for call in recovered.modelCalls], [
                    (1, 1, "error"), (2, 1, "tools"), (2, 2, "final"), (2, 3, "final"),
                ])
                self.assertEqual(recovered.modelCalls[0].httpStatus, 429)
                self.assertEqual(client.get(ROOT + "/tasks").json()["automation"]["state"], "watching")
            self.assertEqual(len(server.requests), 4)

    def test_invalid_queue_rows_are_isolated_and_the_next_task_still_runs(self):
        for ident in ("broken", "mismatch", "legacy", "expired", "request", "pretend_failed", "healthy"):
            request = AgentTaskRequest(question=ident, priority=1 if ident == "healthy" else 100)
            state = AgentTaskResult(id=ident, createdAt=NOW, question=ident, rounds=0, toolCalls=0,
                                    priority=request.priority,
                                    status="running" if ident in ("legacy", "expired") else "queued")
            self.store.save_agent_task(state, request, lease_until=NOW if ident == "expired" else None)
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_task SET data='not-json' WHERE id IN ('broken','legacy','expired')")
            db.execute("UPDATE research_agent_task SET data=json_set(data, '$.id', 'healthy') WHERE id='mismatch'")
            db.execute("UPDATE research_agent_task SET request='{}' WHERE id='request'")
            db.execute("UPDATE research_agent_task SET data=json_set(data, '$.status', 'failed') WHERE id='pretend_failed'")
        self.assertFalse(self.store.recover_unleased_agent_tasks(NOW))
        current, _ = self.store.claim_next_agent_task("worker", NOW, NOW + timedelta(minutes=1))
        self.assertEqual(current.id, "healthy")
        for compact in (True, False):
            rows = self.store.agent_tasks(status="failed", compact=compact)
            self.assertEqual(len(rows), 6)
            self.assertTrue(all(row.retryBlocked == "invalid_archive" for row in rows))
            self.assertNotIn("pretend_failed", self.store.agent_task("pretend_failed").question)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT data FROM research_agent_task WHERE id='broken'").fetchone()[0], "not-json")
        self.assertEqual(self.store.agent_task("healthy").status, "running")
        self.assertIsNone(self.store.claim_next_agent_task("other", NOW, NOW + timedelta(minutes=1)))

    def test_invalid_retry_time_worker_lease_and_attempt_counts_cannot_block_valid_claims(self):
        for name in ("delay", "lease", "count", "mismatch", "capacity", "healthy"):
            state = AgentTaskResult(id=name, createdAt=NOW, question=name, rounds=0, toolCalls=0,
                                    priority=1 if name == "healthy" else 90, status="running" if name == "lease" else "queued",
                                    attempts=2**63 - 1 if name == "capacity" else 0)
            self.store.save_agent_task(state)
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_task SET lease_until='unknown' WHERE id='lease'")
            db.execute("UPDATE research_agent_task SET available_at='later' WHERE id='delay'")
            db.execute("UPDATE research_agent_task SET attempts='bad' WHERE id='count'")
            db.execute("UPDATE research_agent_task SET attempts=9 WHERE id='mismatch'")
        self.assertIsNone(self.store.agent_task_metrics(NOW, 1)["nextRetryAt"])
        claimed, _ = self.store.claim_next_agent_task("a", NOW, NOW + timedelta(seconds=45), max_running=1)
        self.assertEqual(claimed.id, "healthy")
        self.assertIsNone(self.store.claim_next_agent_task("b", NOW, NOW + timedelta(seconds=45), max_running=1))
        failures = self.store.agent_tasks("failed")
        self.assertEqual(len(failures), 5)
        self.assertTrue(all(t.retryBlocked == "invalid_archive" for t in failures))

    def test_damaged_lease_cannot_be_renewed_or_used_to_commit_a_result(self):
        task = AgentTaskResult(id="lost", createdAt=NOW, question="检查", status="queued", rounds=0, toolCalls=0)
        self.store.save_agent_task(task)
        until = NOW + timedelta(minutes=1)
        claimed, _ = self.store.claim_next_agent_task("a", NOW, until)
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_task SET lease_until='unknown' WHERE id='lost'")
        self.assertFalse(self.store.renew_agent_lease("lost", "a", claimed.attempts, until))
        self.assertFalse(self.store.save_agent_task(claimed.model_copy(update={"status": "completed"}), owner="a"))
        self.assertIsNone(self.store.claim_next_agent_task("b", NOW, until, max_running=1))
        self.assertEqual(self.store.agent_task("lost").retryBlocked, "invalid_archive")

    def test_bad_index_and_payload_do_not_obscure_healthy_queue_or_invent_a_timestamp(self):
        task = AgentTaskResult(id="visible", createdAt=NOW, question="可读", status="queued", rounds=0, toolCalls=0)
        self.store.save_agent_task(task)
        with self.store.connect() as db:
            db.execute("""INSERT INTO research_agent_task(id, created, status, data, available_at)
                          VALUES ('damaged', 'zzz', 'queued', 'damaged-json', 'unknown')""")
        self.assertIsNone(self.store.agent_task("damaged"))
        self.assertEqual(self.store.agent_tasks(limit=1, compact=True), [task])
        self.assertEqual(self.store.agent_task_metrics(NOW, 1)["oldestQueuedAt"], NOW)
        self.assertIsNone(self.store.latest_agent_finding())

    def test_automatic_task_cannot_be_replayed_with_portfolio_permissions(self):
        self.report()
        task, = self.scan()
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_task SET request=json_set(request,'$.scopes[0]','portfolio')")
        self.assertIsNone(self.store.claim_next_agent_task("worker", self.now, self.now + timedelta(minutes=1), "local_model"))
        self.assertEqual(self.store.agent_task(task.id).retryBlocked, "invalid_archive")

    def test_lease_recovery_cannot_relabel_broken_or_cancelled_payloads_as_ready(self):
        for owner in ("expired", "closing"):
            for mismatch in ("id", "status", "attempts"):
                ident = owner + mismatch
                state = AgentTaskResult(id=ident, createdAt=NOW, status="running", question="核对行情",
                                        rounds=1, toolCalls=0, attempts=1)
                until = NOW if owner == "expired" else NOW + timedelta(minutes=1)
                self.store.save_agent_task(state, AgentTaskRequest(question=state.question),
                                           lease_until=until, worker_id=owner)
                change = {"id": "other", "status": "cancelled", "attempts": 2}[mismatch]
                damaged = state.model_copy(update={mismatch: change})
                with self.store.connect() as db:
                    db.execute("UPDATE research_agent_task SET data=? WHERE id=?", (damaged.model_dump_json(), ident))
        self.store.release_agent_leases("closing", NOW)
        self.assertIsNone(self.store.claim_next_agent_task("new", NOW, NOW + timedelta(minutes=1)))
        self.assertEqual(len(self.store.agent_tasks("failed")), 6)
        with self.store.connect() as db:
            for owner in ("expired", "closing"):
                row = db.execute("SELECT isolated,data FROM research_agent_task WHERE id=?", (owner + "status",)).fetchone()
                self.assertEqual((row[0], json.loads(row[1])["status"]), (1, "cancelled"))

    def test_read_only_monitor_before_tasks_and_before_worker_columns_never_migrates(self):
        early = AgentTaskResult(id="early", question="历史研究", createdAt=NOW, status="queued", rounds=0, toolCalls=0)
        for stage in ("empty", "minimal", "before_autonomy"):
            with self.subTest(stage=stage):
                path = self.path.parent / f"{stage}.sqlite3"
                db = sqlite3.connect(path)
                try:
                    db.execute("CREATE TABLE archive_marker(id INTEGER)")
                    if stage != "empty":
                        db.execute("CREATE TABLE research_agent_task(id TEXT PRIMARY KEY, created TEXT, status TEXT, data TEXT)")
                        db.execute("INSERT INTO research_agent_task VALUES (?,?,?,?)",
                                   (early.id, NOW.isoformat(), early.status, early.model_dump_json(exclude_defaults=True)))
                    if stage == "before_autonomy":
                        for name in ("request", "worker_id", "available_at", "lease_until"):
                            db.execute(f"ALTER TABLE research_agent_task ADD COLUMN {name} TEXT")
                        db.execute("UPDATE research_agent_task SET request=?",
                                   (AgentTaskRequest(question=early.question).model_dump_json(),))
                    db.commit()
                finally:
                    db.close()
                before = path.read_bytes()
                reader = ResearchStore(path, read_only=True)
                try:
                    engine = SimpleNamespace(store=reader, automatic=True, local_model=self.engine.local_model)
                    manager = ResearchTaskManager(lambda: engine, lambda: self.markets, reader, clock=lambda: NOW)
                    monitor = asyncio.run(manager.monitor(limit=1, compact=True))
                    self.assertEqual(monitor.automation.state, "read_only")
                    self.assertEqual(monitor.metrics.total, int(stage != "empty"))
                    self.assertEqual(monitor.tasks, [] if stage == "empty" else [early])
                    self.assertEqual(monitor.metrics.activeWorkers, 0)
                    self.assertIsNone(monitor.metrics.nextRetryAt)
                    self.assertIsNone(monitor.latestFinding)
                    self.assertIsNone(monitor.quality)
                    request = reader.agent_task_request(early.id)
                    self.assertEqual(request.question if request else None,
                                     early.question if stage == "before_autonomy" else None)
                    self.assertEqual(reader.agent_task(early.id), None if stage == "empty" else early)
                finally:
                    reader.close()
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(self.engine.local_model.requests)
                if stage != "empty":
                    # A later writable open adds the missing columns and keeps the old task.
                    writer = ResearchStore(path)
                    try:
                        claimed, _ = writer.claim_next_agent_task("new", NOW, NOW + timedelta(seconds=60))
                        self.assertEqual((claimed.id, claimed.attempts), (early.id, 1))
                    finally:
                        writer.close()

    def test_read_only_archive_cannot_mutate_tasks(self):
        self.engine.automatic = False
        state = AgentTaskResult(id="readonly", createdAt=NOW, status="cancelled", question="核对行情",
                                rounds=1, toolCalls=0)
        self.store.save_agent_task(state, AgentTaskRequest(question=state.question))
        reader = ResearchStore(self.path, read_only=True)
        self.addCleanup(reader.close)
        with patch.object(self.app.state.agent_tasks, "store", reader), TestClient(self.app) as client:
            self.assertEqual(client.get(ROOT + "/tasks/readonly").json()["status"], "cancelled")
            for action in ("retry", "cancel"):
                response = client.post(ROOT + "/tasks/readonly/" + action)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"], "agent_read_only")
        self.assertEqual(self.store.agent_task(state.id), state)
        self.assertFalse(auto.topic_page(self.store, "all", 1).items)

    def test_old_automatic_retry_cannot_overtake_a_new_assignment(self):
        self.report()
        task, = self.scan()
        self.store.save_agent_task(task.model_copy(update={"status": "needs_review"}))
        stale = self.store.agent_task(task.id)
        self.assertIsNone(stale.retryBlocked)
        self.report("second")
        newer, = self.scan()
        self.assertEqual(self.store.agent_task(task.id).retryBlocked, "superseded")
        self.assertFalse(self.store.save_agent_task(task, expected=("needs_review", 0)))
        self.assertEqual([row.id for row in self.store.agent_tasks(status="queued")], [newer.id])

    def test_receipt_order_and_tool_identity_are_verified_on_every_archive_read(self):
        self.report()
        pending, = self.scan()
        done = self.run_task(pending)
        self.assertTrue(valid_finding(done))
        self.assertEqual(done.steps[0].tool, "price_window")
        for field in ("tool", "query", "output", "missing_draft", "wrong_stage", "stale_attempt", "audit_only"):
            with self.subTest(field=field):
                altered = done.model_copy(deep=True)
                if field == "tool":
                    altered.steps[0].tool = "compare_report"
                    altered.steps[0].arguments = {"kind": "related", "limit": 10}
                    altered.steps[0].output = {"count": len(altered.steps[0].evidenceIds),
                                               "asOf": altered.origin.asOf.isoformat()}
                elif field == "query":
                    altered.steps[0].arguments["sessions"] = 60
                elif field == "output":
                    altered.steps[0].output["start"] = "2005-01-03"
                elif field == "missing_draft":
                    altered.reviews = [altered.reviews[-1]]
                elif field == "wrong_stage":
                    altered.modelCalls[0].phase = "challenge"
                elif field == "stale_attempt":
                    altered.modelCalls[-1].attempt += 1
                else:
                    altered.modelCalls = [altered.modelCalls[-1]]
                    altered.modelCalls[0].round = altered.reviews[-1].round = altered.rounds = 1
                self.assertFalse(valid_finding(altered))
                self.store.save_agent_task(altered)
                self.assertEqual(self.store.agent_task(done.id).retryBlocked, "invalid_archive")

    def test_valid_json_with_unverifiable_evidence_never_becomes_a_finding_or_baseline(self):
        self.report("first")
        first, = self.scan()
        self.run_task(first)
        self.report("second")
        second, = self.scan()
        good = self.run_task(second)
        self.assertEqual(self.store.latest_agent_finding().id, second.id)
        for issue in ("dangling", "input", "cycle", "duplicate", "unreviewed", "changed_value",
                      "wrong_report", "wrong_subject", "removed_origin"):
            with self.subTest(issue):
                altered = good.model_copy(deep=True)
                trace = next(item for item in altered.evidence if item.calculation)
                if issue == "dangling":
                    altered.reading.risks[0].evidenceIds = ["nonexistent"]
                elif issue == "input":
                    altered.evidence = [x for x in altered.evidence if x.id != trace.calculation.inputEvidenceIds[0]]
                elif issue == "cycle":
                    trace.calculation.inputEvidenceIds = [trace.id]
                elif issue == "duplicate":
                    altered.evidence.append(altered.evidence[0])
                elif issue == "unreviewed":
                    altered.reviews.pop()
                elif issue == "wrong_report":
                    altered.origin.reportId = first.origin.reportId
                elif issue == "wrong_subject":
                    next(item for item in altered.evidence if item.id == "second").instruments = ["XNAS:WDC"]
                elif issue == "removed_origin":
                    altered.origin = None
                else:
                    next(item for item in altered.evidence if item.id == "second").value = 123456
                self.store.save_agent_task(altered)
                self.assertEqual(self.store.agent_task(second.id).retryBlocked, "invalid_archive")
                self.assertEqual(self.store.agent_tasks(compact=True)[0].retryBlocked, "invalid_archive")
                self.assertEqual(self.store.latest_agent_finding().id, first.id)
                with self.assertLogs("backend.research_autonomy", level="WARNING"):
                    topic_page = auto.topic_page(self.store, "all", 1)
                self.assertFalse(topic_page.items)
                self.assertEqual(topic_page.unverifiedOnPage, 1)
                with self.store.connect() as db:
                    self.assertEqual(auto._previous(db, "XNAS:MU").id, first.id)
        self.report("third")
        next_task, = self.scan()
        self.assertEqual(next_task.origin.previousTaskId, first.id)

    def test_invalid_archive_rows_cannot_block_future_reports_or_leak_into_monitor(self):
        self.report()
        task, = self.scan()
        self.run_task(task)
        broken = self.report("broken")
        self.report("new")
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_task SET data='{}' WHERE id=?", (task.id,))
            db.execute("UPDATE research_report SET data='{}' WHERE id=?", (broken.id,))
        self.assertIsNone(self.store.latest_agent_finding())
        with self.assertLogs("backend.research_autonomy", level="WARNING"):
            for scope in ({}, {"history": "XNAS:MU"}, {"report_id": task.origin.reportId}):
                unseen = auto.topic_page(self.store, "all", 1, **scope)
                self.assertEqual((unseen.total, unseen.unverifiedOnPage, unseen.items), (1, 1, []))
            latest, = self.scan()
        self.assertEqual(latest.origin.evidenceIds, ["new"])
        self.assertIsNone(latest.origin.previousTaskId)
        self.assertFalse(self.scan())

    def test_expired_worker_cannot_renew_or_publish_before_another_worker_arrives(self):
        self.report()
        task, = self.scan()
        expiry = self.now + timedelta(seconds=5)
        claimed, _ = self.store.claim_next_agent_task("first", self.now, expiry, "local_model")
        later = expiry + timedelta(seconds=10)
        self.assertFalse(self.store.renew_agent_lease(task.id, "first", 1, later, lease_clock=lambda: expiry))
        self.assertFalse(self.store.save_agent_task(claimed.model_copy(update={"status": "failed"}),
                                                    owner="first", lease_clock=lambda: expiry))
        second, _ = self.store.claim_next_agent_task("second", expiry, later, "local_model")
        self.assertEqual((second.id, second.attempts), (task.id, 2))
        self.assertTrue(self.store.renew_agent_lease(task.id, "second", 2, later, lease_clock=lambda: expiry))

    def test_concurrent_starts_can_recover_from_a_failed_engine_lookup(self):
        async def check():
            calls = 0

            def engine():
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise RuntimeError("offline")
                return self.engine

            manager = ResearchTaskManager(engine, lambda: self.markets, self.store,
                                          clock=lambda: self.now, max_concurrency=1)
            try:
                with self.assertRaises(RuntimeError):
                    await manager.start()
                self.assertFalse(manager._workers)
                await asyncio.gather(*(manager.start() for _ in range(5)))
                self.assertEqual(len(manager._workers), 1)
                self.assertTrue(manager._supervisor and not manager._supervisor.done())
            finally:
                await manager.close()

        asyncio.run(check())

    def test_old_worker_cannot_resurrect_cancelled_task_or_overwrite_new_claim(self):
        request = AgentTaskRequest(question="研究")
        task = AgentTaskResult(id="lease", createdAt=NOW, question="研究", rounds=0, toolCalls=0, status="queued")
        self.store.save_agent_task(task, request)
        old, _ = self.store.claim_next_agent_task("first", NOW, NOW + timedelta(seconds=3))
        later = NOW + timedelta(seconds=4)
        current, _ = self.store.claim_next_agent_task("second", later, later + timedelta(minutes=1))
        self.assertFalse(self.store.save_agent_task(old.model_copy(update={"status": "completed"}), owner="first"))
        self.assertFalse(self.store.renew_agent_lease("lease", "first", 1, later))
        self.assertEqual(self.store.agent_task("lease"), current)
        self.assertTrue(self.store.save_agent_task(current.model_copy(update={"status": "cancelled"}),
                                                   expected=("running", 2)))
        self.assertFalse(self.store.save_agent_task(current, owner="second"))
        self.assertEqual(self.store.agent_task("lease").status, "cancelled")

    def test_topic_monitor_follows_newest_state_and_preserves_older_cited_finding(self):
        self.report()
        first, = self.scan()
        self.run_task(first)
        self.report("second")
        follow, = self.scan()
        result = self.run_task(follow)
        result.tracking.verdict = "challenged"
        self.store.save_agent_task(result)
        self.assertEqual(auto.topic_page(self.store, "challenged", 1).total, 1)
        self.assertEqual(auto.topic_page(self.store, "follow_up", 1).items[0].updates, 2)
        self.report("third")
        third, = self.scan()
        failed = third.model_copy(update={"status": "needs_review", "limitations": ["缺少同期对照"]})
        self.store.save_agent_task(failed)
        self.assertEqual(auto.topic_page(self.store, "challenged", 1).total, 0)
        self.assertEqual(auto.topic_page(self.store, "attention", 1).items[0].issue, "缺少同期对照")
        self.assertEqual(auto.status(self.engine, self.now).needsAttention, 1)
        self.report("fourth")
        fourth, = self.scan()
        self.assertEqual(fourth.origin.previousTaskId, follow.id)
        self.assertEqual(auto.status(self.engine, self.now).needsAttention, 0)
        self.engine.automatic = False
        with TestClient(self.app) as client:
            monitor = client.get(ROOT + "/tasks?limit=1&compact=true&topicPage=10").raise_for_status().json()
            self.assertEqual(monitor["tasks"][0]["id"], fourth.id)
            self.assertEqual(monitor["topics"]["page"], 1)
            self.assertEqual(monitor["topics"]["items"][0]["updates"], 4)
            self.assertEqual(monitor["latestFinding"]["id"], follow.id)
            self.assertFalse(monitor["latestFinding"]["steps"])
            latest = monitor["latestFinding"]
            self.assertTrue(latest["evidence"])
            self.assertEqual([row["id"] for row in latest["evidence"]],
                             [result.evidence[i - 1].id for i in latest["evidenceNumbers"]])
            self.assertFalse(client.get(ROOT + "/tasks?compact=true&status=completed").json()["tasks"][0]["evidence"])
            self.assertTrue(client.get(ROOT + "/tasks?status=completed").json()["tasks"][0]["evidence"])
            self.assertTrue(client.get(ROOT + "/tasks/" + follow.id).json()["steps"])

    def test_fixed_close_respects_exchange_holidays_and_waits_until_due_unless_interrupted(self):
        self.report("start", value=100, session=date(2026, 11, 20))
        first, = self.scan()
        model = FixedHorizon()
        baseline = self.run_task(first, model)
        self.assertEqual(baseline.status, "completed", baseline.limitations)
        self.assertEqual(model.requests[0]["sessionTargets"]["E1"]["5"], "2026-11-30")
        self.assertEqual(baseline.tracking.condition.targetDate, date(2026, 11, 30))
        self.report("early", value=110, session=date(2026, 11, 23))
        self.assertFalse(self.scan())
        self.report("important", value=112, session=date(2026, 11, 24), signal=True)
        interrupted, = self.scan()
        waiting = self.run_task(interrupted, FixedHorizon())
        self.assertEqual(waiting.comparison.result, "pending")
        self.assertEqual(waiting.tracking.condition, baseline.tracking.condition)
        self.report("friday", value=115, session=date(2026, 11, 27))
        self.assertFalse(self.scan())
        self.report("due", value=95, session=date(2026, 11, 30))
        current, = self.scan()
        analyst = FixedHorizon()
        result = self.run_task(current, analyst)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual(result.comparison.result, "missed")
        self.assertFalse(result.comparison.fromSeries)
        self.assertEqual(analyst.requests[0]["previous"]["comparison"]["targetDate"], "2026-11-30")
        record, = auto.topic_page(self.store, "all", 1, "XNAS:MU").outcomes.items
        self.assertEqual((record.sessions, record.expected, record.observed), (5, "higher", "lower"))

    def test_skipped_target_recovers_exact_archived_close_and_pins_its_provenance(self):
        self.report("warmup")
        prices = {bar.sessionDate.day: bar.close for bar in self.snapshots["XNAS:MU"].bars
                  if (bar.sessionDate.year, bar.sessionDate.month) == (2026, 11)}
        self.report("start", value=prices[19], session=date(2026, 11, 19))
        first, = self.scan()
        self.run_task(first, FixedHorizon())
        missed = self.report("late", value=prices[30], session=date(2026, 11, 30))
        current, = self.scan()
        result = self.run_task(current, FixedHorizon())
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual(result.comparison.condition.targetDate, date(2026, 11, 27))
        self.assertTrue(result.comparison.fromSeries)
        self.assertEqual(result.comparison.observedInReportId, missed.id)
        values = {item.id: item for item in result.evidence}
        target = values[result.comparison.observedId]
        self.assertEqual((target.eventDate, target.value), (date(2026, 11, 27), prices[27]))
        self.assertEqual(values[result.comparison.deltaId].value, prices[27] - prices[19])
        self.assertEqual(values["late"].value, prices[30])
        self.assertEqual(self.store.agent_task(current.id), result)

    def test_missing_or_rebased_target_never_scores_a_later_close(self):
        self.report("start", value=999, session=date(2026, 11, 19))
        first, = self.scan()
        self.run_task(first, FixedHorizon())
        self.report("late", value=1000, session=date(2026, 11, 30))
        current, = self.scan()
        for snapshot in (True, False):
            with self.subTest(snapshot=snapshot):
                if not snapshot:
                    with self.store.connect() as db:
                        db.execute("DELETE FROM report_snapshot WHERE report_id=?", (current.origin.reportId,))
                investigation = prepare(self.store, current.origin, demo=True)
                self.assertEqual(investigation.comparison.result, "unobserved")
                self.assertIsNone(investigation.comparison.observedId)
        self.assertFalse(auto.topic_page(self.store, "all", 1, "XNAS:MU").outcomes.items)

    def test_periods_and_execution_controls_do_not_coerce_booleans_or_float_values(self):
        for schema, field, other in (
            (AgentCondition, "sessions", {"evidenceId": "E1", "direction": "higher"}),
            (MacroWindow, "observations", {}), (Window, "sessions", {}), (RiskWindow, "sessions", {}),
            (Context, "limit", {}), (AgentTaskRequest, "maxRounds", {"question": "test"}),
        ):
            for invalid in (True, False, "5", 5.0, 1.0):
                with self.subTest(schema=schema.__name__, value=invalid), self.assertRaises(ValueError):
                    schema.model_validate_json(json.dumps({field: invalid, **other}))
            self.assertEqual(getattr(schema.model_validate({field: 5 if schema != MacroWindow else 3, **other}), field),
                             5 if schema != MacroWindow else 3)

    def test_mismatched_subject_cannot_trigger_a_task_or_resolve_a_direction_condition(self):
        report = self.report("input")
        before = report.evidence[0].model_copy()
        after = report.evidence[0]
        after.instruments = ["XNAS:WDC"]
        after.eventDate += timedelta(days=1)
        after.value += 100
        report.marks[0].date = after.eventDate
        report.marks[0].value = after.value
        self.assertFalse(auto.candidates(report, self.now, demo=True))
        condition = AgentCondition(evidenceId=before.id, direction="higher")
        result, delta = compare_observation(condition, before, [after])
        self.assertEqual(result.result, "incomparable")
        self.assertIsNone(delta)

    def test_horizon_cannot_be_backdated_forged_or_assigned_to_a_macro_print(self):
        self.report("start", value=100, session=date(2026, 11, 20))
        first, = self.scan()
        bad = FixedHorizon()
        bad.date_override = "2026-11-26"
        result = self.run_task(first, bad)
        self.assertEqual(result.status, "needs_review")
        item = next(row for row in result.evidence if row.id == "start").model_copy(update={"source": "market"})
        self.assertIsNone(session_target(item, 5, NOW))
        self.assertIsNone(session_target(item.model_copy(update={"kind": "macro"}), 5))
        coin = item.model_copy(update={"instruments": ["CRYPTO:BTC-USD"]})
        self.assertEqual(session_target(coin, 5), date(2026, 11, 25))
        self.assertEqual(session_target(coin, 1), date(2026, 11, 21))
        self.assertEqual(session_target(item, 1), date(2026, 11, 23))

    def test_recent_quality_includes_failed_research_but_excludes_manual_work_cancelled_and_incomplete_usage(self):
        self.assertIsNone(auto.run_quality(self.store))
        self.report()
        job, = self.scan()
        done = self.run_task(job, Analyst(repair=True))
        self.assertEqual(done.status, "completed")
        self.assertEqual(len(done.modelCalls), 4)
        for receipt, duration in zip(done.modelCalls, [800, 50, 120, 260], strict=True):
            receipt.durationMs = duration
        done.modelCalls[0].inputTokens, done.modelCalls[0].outputTokens = 100, 40
        done.modelCalls[1].inputTokens = 4000  # Partial usage never contributes to either total.
        done.modelCalls[2].inputTokens, done.modelCalls[2].outputTokens = 50, 0
        done.automaticRetries = 1
        self.store.save_agent_task(done)
        manual = done.model_copy(update={"id": "private-question", "origin": None})
        self.store.save_agent_task(manual)
        quality = auto.run_quality(self.store)
        self.assertEqual((quality.sampled, quality.published, quality.revised), (1, 1, 1))
        self.assertEqual((quality.calls, quality.challengeCalls, quality.invalidReplies), (4, 1, 1))
        self.assertEqual((quality.p50Ms, quality.p95Ms), (120, 800))
        self.assertEqual((quality.inputTokens, quality.outputTokens, quality.usageSamples), (150, 40, 2))
        self.assertNotIn(manual.id, quality.model_dump_json())
        expected = {}
        for index, kind in enumerate(("cancelled", "service", "invalid_reply", "insufficient", "review",
                                      "waiting", "invalid_reply", "archive")):
            self.report("row-" + kind, value=500 + index)
            task, = self.scan()
            outcome = {"service": "timeout", "invalid_reply": "invalid", "insufficient": "insufficient",
                       "waiting": "insufficient"}.get(kind)
            record = task.model_copy(update={
                "status": "failed" if kind == "service" else "cancelled" if kind == "cancelled" else "needs_review",
                "waitingForEvidence": kind == "waiting",
                "modelCalls": [done.modelCalls[-1].model_copy(update={"outcome": outcome})] if outcome else [],
            })
            self.store.save_agent_task(record)
            if kind == "archive":
                with self.store.connect() as db:
                    db.execute("UPDATE research_agent_task SET data='invalid-sensitive' WHERE id=?", (task.id,))
            if kind != "cancelled":
                expected[kind] = None if kind == "archive" else task.id
        quality = auto.run_quality(self.store)
        self.assertEqual(quality.sampled, 8)
        self.assertEqual(quality.published, 1)
        self.assertEqual(quality.automaticRetries, 1)
        self.assertEqual(quality.invalidReplies, 3)
        self.assertEqual({row.reason: row.latestTaskId for row in quality.issues}, expected)
        self.assertEqual(sum(row.count for row in quality.issues), quality.sampled - quality.published)
        self.assertNotIn("invalid-sensitive", quality.model_dump_json())
        self.assertEqual(quality.usageSamples, 2)
        self.assertEqual(quality.inputTokens, 150)
        self.assertEqual(quality.outputTokens, 40)

    def test_recent_quality_uses_latest_submissions_instead_of_queue_interval_and_accepts_read_only_restore(self):
        for i in range(26):
            self.report(str(i), value=100 + i, snapshot=False)
            job, = self.scan()
            row = job.model_copy(update={"status": "needs_review", "waitingForEvidence": i < 2})
            self.store.save_agent_task(row)
        self.assertEqual(len(self.store.agent_tasks(limit=1)), 1)
        result = auto.run_quality(self.store)
        self.assertEqual(result.sampled, 24)
        issue, = result.issues
        self.assertEqual((issue.reason, issue.latestTaskId, issue.count), ("review", row.id, 24))
        self.assertIsNone(result.p50Ms)
        self.assertIsNone(result.p95Ms)
        self.assertIsNone(result.inputTokens)
        self.assertIsNone(result.outputTokens)
        backup = ResearchStore(self.path, read_only=True)
        self.addCleanup(backup.close)
        self.assertEqual(auto.run_quality(backup), result)

    def test_news_triggered_retest_carries_the_original_close_even_when_not_in_previous_prose(self):
        self.report("initial", value=1100, session=date(2026, 11, 25), change_news=True)
        task, = self.scan()
        self.assertEqual(task.origin.focusEvidenceIds, ["article"])
        prior = self.run_task(task, RetestAnalyst())
        self.assertEqual(prior.status, "completed", prior.limitations)
        self.assertNotIn("initial", prior.reading.summary[0].evidenceIds)
        self.report("fresh", value=800, session=date(2026, 11, 27))
        job, = self.scan()
        analyst = RetestAnalyst()
        follow = self.run_task(job, analyst)
        self.assertEqual(follow.status, "completed", follow.limitations)
        payload = analyst.requests[0]
        metric = payload["metricCheck"]
        self.assertIn(metric["earlierCloseRef"], payload["previous"]["refs"])
        self.assertIn(metric["currentCloseRef"], payload["triggerRefs"])
        rows = {row["ref"]: row for row in payload["evidence"]}
        for field, day in (("earlierCloseRef", "2026-11-25"), ("currentCloseRef", "2026-11-27")):
            self.assertEqual(rows[metric[field]]["kind"], "price")
            self.assertEqual(rows[metric[field]]["eventDate"], day)

    def test_same_report_news_cannot_override_the_close_for_a_due_retest(self):
        self.report("initial", value=1100, session=date(2026, 11, 25))
        initial, = self.scan()
        baseline = self.run_task(initial, RetestAnalyst())
        self.assertEqual(baseline.status, "completed")
        self.report("later", value=800, session=date(2026, 11, 27), change_news=True)
        job, = self.scan()
        self.assertEqual(job.origin.focusEvidenceIds, ["later", "article"])
        analyst = RetestAnalyst()
        follow = self.run_task(job, analyst)
        self.assertEqual(follow.status, "completed", follow.limitations)
        current = analyst.requests[0]["metricCheck"]
        self.assertIn(current["currentCloseRef"], analyst.requests[0]["triggerRefs"])
        self.assertEqual(current["observedDate"], "2026-11-27")
        self.assertEqual(current["observedValue"], follow.metricChecks[0].observedValue)
        self.assertEqual((current["test"], current["status"], current["matchesTest"]), ("change", "continued", False))
        self.assertIn(follow.metricChecks[0].observedEvidenceId, follow.reading.summary[0].evidenceIds)

    def test_retest_verdict_checks_the_registered_test_and_matching_price_pair(self):
        class ComparedRetest(RetestAnalyst):
            mode = "correct"

            async def complete_json(self, system, payload):
                check = payload["metricCheck"]
                previous = check["earlierCloseRef"]
                if self.mode == "old_article":
                    previous = next(row["ref"] for row in payload["evidence"]
                                    if row["kind"] == "news" and row["ref"] in payload["previous"]["refs"])
                refs = [check["currentCloseRef"], previous, check["ref"]]
                answer = final(refs, review=bool(payload.get("draft")),
                               verdict="supported" if self.mode == "wrong" else "challenged")
                if self.mode == "prediction":
                    answer["reading"]["summary"][0]["text"] = "前次预期的相对强弱反转未出现。"
                if self.mode == "verdict_in_text":
                    answer["reading"]["summary"][0]["text"] = "复测支持上次判断。"
                if self.mode == "implied_prediction":
                    answer["reading"]["summary"][0]["text"] = "符合前次登记的复测方向。"
                return json.dumps(answer)

        self.report("first", value=1100, session=date(2026, 11, 25), change_news=True)
        original, = self.scan()
        self.assertEqual(self.run_task(original, RetestAnalyst()).status, "completed")
        self.report("next", value=800, session=date(2026, 11, 27))
        job, = self.scan()
        analyst = ComparedRetest()
        for mode, expected in (("wrong", "matchesTest"), ("old_article", "前后收盘编号"),
                               ("prediction", "核查问题"), ("verdict_in_text", "核查问题"),
                               ("implied_prediction", "核查问题")):
            analyst.mode = mode
            blocked = self.run_task(job, analyst)
            self.assertEqual(blocked.status, "needs_review")
            self.assertIn(expected, blocked.limitations[-1])
        analyst.mode = "correct"
        checked = self.run_task(job, analyst)
        self.assertEqual(checked.status, "completed", checked.limitations)
        self.assertEqual(checked.metricChecks[0].status, "continued")
        self.assertEqual(checked.tracking.verdict, "challenged")

    def test_quantitative_repair_must_verify_both_sides_of_a_registered_retest(self):
        class Repair(RetestAnalyst):
            corrupt = ""

            async def complete_json(self, system, payload):
                self.requests.append(payload)
                metric = payload["metricCheck"]
                ref = metric["ref"]
                if payload.get("draft"):
                    return json.dumps({"action": "final", "audit": {
                        "directions": {ref: "higher"},
                        "counterexample": {"text": "收盘的表现没有包含分红。", "evidenceIds": [ref]},
                    }})
                if "planTemplate" not in payload:
                    return json.dumps({"action": "final", "reading": {"summary": ["invalid"]}})
                submitted = json.loads(json.dumps(payload["planTemplate"]))
                plan = submitted["plan"]
                plan.update(verdict="challenged", observations={ref: "higher"},
                            risk={"ref": ref, "direction": "higher", "limit": "path"},
                            follow={"ref": ref, "test": "repeat"})
                plan["retestCheck"]["earlierDirection"] = "higher"
                if self.corrupt == "verdict":
                    plan["verdict"] = "supported"
                elif self.corrupt:
                    plan["retestCheck"][self.corrupt] = "lower" if self.corrupt == "earlierDirection" else ref
                return json.dumps(submitted)

        self.report("initial", value=1100, session=date(2026, 11, 25))
        original, = self.scan()
        self.run_task(original, RetestAnalyst())
        self.report("fresh", value=800, session=date(2026, 11, 27))
        job, = self.scan()
        for field in ("earlierDirection", "earlierCloseRef", "currentCloseRef", "verdict"):
            agent = Repair()
            agent.corrupt = field
            blocked = self.run_task(job, agent)
            self.assertEqual(blocked.status, "needs_review", field)
        result = self.run_task(job, Repair())
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual(result.tracking.verdict, "challenged")
        self.assertEqual(result.reading.summary[0].evidenceIds[:2], ["initial", "fresh"])
        self.assertIn("方向延续", result.reading.summary[0].text)
        self.assertTrue(result.reviews[-1].directionChecks)
        self.assertTrue(valid_finding(result))

    def test_retest_uses_original_window_even_after_news_and_distinguishes_smaller_gain_from_reversal(self):
        self.report("initial", value=1100, session=date(2026, 11, 25))
        task, = self.scan()
        start = self.run_task(task, RetestAnalyst())
        self.assertEqual(start.status, "completed", start.limitations)
        baseline, = start.metricChecks
        self.assertEqual(baseline.arguments, {"sessions": 5})
        self.assertEqual((baseline.status, baseline.referenceValue), ("pending", 0))
        self.assertEqual(baseline.sourceEvidenceId, start.tracking.retest.evidenceId)
        self.report("initial", value=1100, session=date(2026, 11, 25), change_news=True)
        intervening, = self.scan()
        interim = self.run_task(intervening, RetestAnalyst(register=False, watch="news"))
        self.assertEqual(interim.status, "completed", interim.limitations)
        self.assertEqual(interim.metricChecks, [baseline])
        self.assertEqual(interim.steps[0].requestedBy, "model")
        self.report("fresh", value=800, session=date(2026, 11, 27))
        follow, = self.scan()
        self.assertIn("指标复测", follow.origin.reason)
        analyst = RetestAnalyst()
        second = self.run_task(follow, analyst)
        self.assertEqual(second.status, "completed", second.limitations)
        check, next_check = second.metricChecks
        self.assertEqual(check.sourceTaskId, start.id)
        self.assertEqual(next_check.sourceTaskId, second.id)
        self.assertEqual((check.status, next_check.status), ("continued", "pending"))
        self.assertGreater(check.observedValue, 0)
        self.assertLess(check.observedValue, check.value)
        self.assertEqual(len(second.steps), 1)
        self.assertEqual((second.steps[0].requestedBy, second.steps[0].arguments), ("system", {"sessions": 5}))
        self.assertEqual(analyst.requests[0]["metricCheck"]["status"], "continued")
        self.assertEqual(analyst.requests[0]["metricCheck"]["earlierValue"], check.value)
        self.assertNotIn(start.id, json.dumps(analyst.requests))
        self.report("break", value=50, session=date(2026, 11, 30))
        changed, = self.scan()
        last = self.run_task(changed, RetestAnalyst(register=False))
        self.assertEqual(last.status, "completed", last.limitations)
        flipped, = last.metricChecks
        self.assertEqual(flipped.status, "changed")
        self.assertLess(flipped.observedValue, 0)
        self.assertEqual(flipped.observedDate, date(2026, 11, 30))
        self.assertEqual(flipped.sourceTaskId, second.id)
        self.assertIn(flipped.observedEvidenceId, last.reading.summary[0].evidenceIds)
        self.assertTrue(valid_finding(self.store.agent_task(last.id)))
        recent = auto.run_quality(self.store)
        self.assertEqual(recent.unverifiedFollowUps, 0)
        self.assertEqual([(row.sourceTaskId, row.taskId, row.result) for row in recent.followUps],
                         [(second.id, last.id, "changed"), (start.id, second.id, "continued")])
        flip, sustained = recent.followUps
        self.assertEqual((flip.referenceDirection, flip.observedDirection, flip.referenceValue), ("higher", "lower", 0))
        self.assertEqual((sustained.referenceDirection, sustained.observedDirection), ("higher", "higher"))
        self.assertEqual(sustained.sourceEvidenceId, baseline.sourceEvidenceId)
        self.assertEqual(sustained.observedEvidenceId, check.observedEvidenceId)
        self.assertEqual(self.store.latest_agent_finding().metricChecks, last.metricChecks)
        page = auto.topic_page(self.store, "all", 1, "XNAS:MU")
        self.assertEqual(page.items[0].metricChecks, last.metricChecks)
        self.assertEqual(auto.topic_page(self.store, "retests", 1, "XNAS:MU").total, 4)
        self.assertEqual(auto.topic_page(self.store, "retests", 1).total, 1)
        self.assertEqual(auto.topic_page(self.store, "missed", 1).total, 0)
        self.assertEqual(page.unverifiedOnPage, 0)
        self.assertFalse(page.outcomes.items)
        self.assertFalse(self.scan())

    def test_retest_replay_rejects_a_changed_baseline_method_or_direction(self):
        self.report("baseline", value=420, session=date(2026, 11, 27))
        task, = self.scan()
        original = self.run_task(task, RetestAnalyst(tool="risk_window", position=3))
        self.assertEqual(original.status, "completed", original.limitations)
        self.report("next", value=440, session=date(2026, 11, 30))
        current, = self.scan()
        reviewed = self.run_task(current, RetestAnalyst(tool="risk_window", position=3, register=False))
        self.assertEqual(reviewed.status, "completed", reviewed.limitations)
        check, = reviewed.metricChecks
        self.assertIn(check.status, ("continued", "changed"))
        self.assertEqual(check.arguments, {"sessions": 5, "comparison": "previous"})
        self.assertEqual(reviewed.steps[0].arguments, check.arguments)
        for field, value in (("status", "pending"), ("value", 81), ("observedValue", 999),
                             ("observedDate", None), ("sourceTaskId", reviewed.id),
                             ("referenceValue", 1), ("title", "Other"), ("test", "repeat"),
                             ("sourceEvidenceId", "wrong"), ("arguments", {"sessions": 1})):
            with self.subTest(field=field):
                forged = reviewed.model_copy(deep=True)
                setattr(forged.metricChecks[0], field, value)
                self.assertFalse(valid_finding(forged))
        for field in ("tracking", "step", "metric"):
            forged = original.model_copy(deep=True)
            if field == "tracking":
                forged.tracking.retest = None
            elif field == "metric":
                forged.metricChecks = []
            else:
                forged.steps[0].arguments["sessions"] = 20
            self.assertFalse(valid_finding(forged))

    def test_retest_intraday_is_not_a_close_and_incompatible_or_missing_data_never_becomes_a_reversal(self):
        from backend.research_agent_retests import latest_close, observe, pending_retest

        self.report("start", value=400, session=date(2026, 11, 27))
        task, = self.scan()
        initial = self.run_task(task, RetestAnalyst())
        baseline, = initial.metricChecks
        close = initial.evidence[0]
        intraday = close.model_copy(update={"id": "intraday", "title": "MU 盘中（延迟）",
                                            "eventDate": date(2026, 11, 30)})
        self.assertEqual(latest_close([intraday, close]), date(2026, 11, 27))
        self.assertIsNone(latest_close([intraday]))
        self.assertIsNone(pending_retest(self.store, initial, [intraday, close]).next_close)
        self.report("next", value=440, session=date(2026, 11, 30))
        current, = self.scan()
        follow = self.run_task(current, RetestAnalyst(register=False))
        self.assertIn(follow.metricChecks[0].status, ("changed", "continued"))
        through = date(2026, 11, 30)
        failed = observe(baseline, through, "XNAS:MU", follow.evidence, [])
        self.assertEqual(failed.status, "unavailable")
        self.assertIsNone(failed.observedValue)
        for field, value in (("source", "another-feed"), ("unit", "EUR")):
            modified = follow.model_copy(deep=True)
            source_ids = set(modified.steps[0].evidenceIds)
            for row in modified.evidence:
                if row.id in source_ids and row.kind == "price":
                    setattr(row, field, value)
            result = observe(baseline, through, "XNAS:MU", modified.evidence, modified.steps)
            self.assertEqual(result.status, "incomparable")
            self.assertIsNone(result.observedEvidenceId)
            self.assertIsNone(result.observedValue)

    def test_retest_cannot_be_satisfied_by_an_unrelated_tool_result_or_an_unchecked_rewrite(self):
        class IgnoresRetest(RetestAnalyst):
            async def complete_json(self, system, payload):
                if len(payload["toolResults"]) == 1:
                    return json.dumps(call("risk_window", sessions=20))
                return json.dumps(final([payload["triggerRefs"][0], payload["toolResults"][1]["evidenceRefs"][0]],
                                        verdict="inconclusive"))

        self.report("baseline", value=400, session=date(2026, 11, 27))
        task, = self.scan()
        self.run_task(task, RetestAnalyst())
        self.report("next", value=440, session=date(2026, 11, 30))
        current, = self.scan()
        reviewed = self.run_task(current, IgnoresRetest())
        self.assertEqual(reviewed.status, "needs_review")
        self.assertIsNone(reviewed.reading)
        self.assertIn("metricCheck.ref", reviewed.limitations[-1])

    def test_retest_rejects_a_raw_close_in_place_of_a_verified_metric_and_cannot_replace_a_price_condition(self):
        class BadRetest(RetestAnalyst):
            async def complete_json(self, system, payload):
                answer = json.loads(await super().complete_json(system, payload))
                if answer["action"] == "final":
                    if self.position == 0:
                        answer["tracking"]["retest"]["evidenceId"] = payload["triggerRefs"][0]
                    else:
                        answer["tracking"]["condition"] = {"evidenceId": payload["testableRefs"][0],
                                                          "direction": "higher"}
                        answer["reading"]["nextChecks"][0]["evidenceIds"].append(payload["testableRefs"][0])
                return json.dumps(answer)

        self.report()
        task, = self.scan()
        for position in (0, 1):
            result = self.run_task(task, BadRetest(tool="risk_window", position=position))
            self.assertEqual(result.status, "needs_review")
            self.assertIn("retestRefs", result.reviews[-1].detail)
            self.assertFalse(result.metricChecks)

    def test_quality_reads_registration_outside_sample_and_never_scores_changed_or_later_conditions(self):
        from backend.research_agent_followups import verified_follow_ups

        self.report("initial", value=100, session=date(2026, 11, 25))
        pending, = self.scan()
        source = self.run_task(pending, ConditionalAnalyst())
        self.report("observed", value=102, session=date(2026, 11, 27))
        pending, = self.scan()
        later = self.run_task(pending, ConditionalAnalyst())
        self.assertEqual(later.comparison.result, "met")
        with self.store.connect() as db:
            seq, = db.execute("SELECT rowid FROM research_agent_origin WHERE task_id=?", (later.id,)).fetchone()
            sample = {later.id: (seq, later)}
            (row,), omitted = verified_follow_ups(db, sample)
            self.assertEqual((row.sourceTaskId, row.result, omitted), (source.id, "met", 0))
            # An earlier observation does not give the system permission to
            # backdate a condition registered after this particular result.
            self.assertEqual(verified_follow_ups(db, sample | {source.id: (seq + 1, source)}), ([], 1))

        edited = source.model_copy(deep=True)
        edited.tracking.condition.direction = "lower"
        self.assertTrue(valid_finding(edited))
        self.store.save_agent_task(edited)
        self.assertEqual(self.store.agent_task(later.id).comparison.result, "met")
        quality = auto.run_quality(self.store)
        self.assertEqual((quality.followUps, quality.unverifiedFollowUps), ([], 1))
        with self.store.connect() as db:
            self.assertEqual(auto.outcome_window(db, "XNAS:MU", prior=later, demo=True).items, [])

    def test_a_carried_copy_cannot_certify_a_missing_direction_registration(self):
        self.report("start", value=100, session=date(2026, 11, 25))
        initial, = self.scan()
        self.run_task(initial, ConditionalAnalyst())
        self.report("start", value=100, session=date(2026, 11, 25), change_news=True)
        interim, = self.scan()
        self.run_task(interim, ConditionalAnalyst())
        self.report("lower", value=90, session=date(2026, 11, 27))
        current, = self.scan()
        task = self.run_task(current, ConditionalAnalyst())
        self.assertEqual(task.comparison.result, "missed")
        self.assertEqual(len(auto.run_quality(self.store).followUps), 1)
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_task SET isolated=1 WHERE id=?", (initial.id,))
        with self.store.connect() as db:
            self.assertFalse(auto.outcome_window(db, "XNAS:MU", prior=task, demo=True).items)
        quality = auto.run_quality(self.store)
        self.assertEqual((quality.followUps, quality.unverifiedFollowUps), ([], 1))

    def test_interim_reports_do_not_displace_a_verified_outcome_in_the_next_investigation(self):
        for day, value in ((24, 105), (25, 100)):
            self.report(str(day), value=value, session=date(2026, 11, day))
            current, = self.scan()
            checked = self.run_task(current, ConditionalAnalyst())
        self.assertEqual(checked.comparison.result, "missed")
        for n in range(25):
            self.report(f"interim-{n}", value=100, session=date(2026, 11, 25))
            current, = self.scan()
            self.assertEqual(self.run_task(current).status, "completed")
        self.report("new", value=110, session=date(2026, 11, 27))
        job, = self.scan()
        investigation = prepare(self.store, job.origin, demo=True)
        self.assertEqual([row.taskId for row in investigation.outcomes.items], [checked.id])

    def test_direction_condition_survives_news_and_checks_only_next_session(self):
        self.report(value=105, session=date(2026, 11, 27))
        task, = self.scan()
        first = self.run_task(task, ConditionalAnalyst())
        self.assertEqual(first.tracking.condition.evidenceId, "base")
        self.report(value=105, session=date(2026, 11, 27), change_news=True)
        task, = self.scan()
        pending = self.run_task(task, ConditionalAnalyst())
        self.assertEqual(pending.status, "completed", pending.limitations)
        self.assertEqual(pending.comparison.result, "pending")
        self.assertEqual(pending.tracking.condition, first.tracking.condition)
        self.assertEqual(pending.tracking.watch, "price")
        self.report("later", value=99, session=date(2026, 11, 30))
        task, = self.scan()
        mistaken = ConditionalAnalyst()
        mistaken.override = "supported"
        invalid = self.run_task(task, mistaken)
        self.assertIn("核查条件未满足", invalid.limitations[-1])
        self.assertEqual(invalid.status, "needs_review")
        self.assertIsNone(invalid.reading)
        analyst = ConditionalAnalyst()
        result = self.run_task(task, analyst)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual(result.tracking.verdict, "challenged")
        self.assertEqual(result.comparison.result, "missed")
        delta = next(row for row in result.evidence if row.id == result.comparison.deltaId)
        self.assertEqual((delta.value, delta.unit), (-6, "USD"))
        self.assertEqual(delta.calculation.inputEvidenceIds, ["later", "base"])
        comparison = analyst.requests[0]["previous"]["comparison"]
        self.assertEqual(comparison["result"], "missed")
        self.assertNotIn("base", comparison.values())

    def test_same_session_correction_does_not_count_as_confirmation(self):
        self.report(value=100, session=date(2026, 11, 27))
        task, = self.scan()
        self.run_task(task, ConditionalAnalyst())
        self.report(value=102, session=date(2026, 11, 27))
        task, = self.scan()
        result = self.run_task(task, ConditionalAnalyst())
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual(result.comparison.result, "revision")
        self.assertEqual(result.tracking.verdict, "inconclusive")
        self.assertNotEqual(result.comparison.observedId, result.comparison.condition.evidenceId)
        self.assertEqual(result.tracking.condition.evidenceId, result.comparison.observedId)
        self.report("revised-follow-up", value=101, session=date(2026, 11, 30))
        follow, = self.scan()
        later = self.run_task(follow, ConditionalAnalyst())
        self.assertEqual(later.status, "completed", later.limitations)
        self.assertEqual(later.comparison.result, "missed")
        delta = next(row for row in later.evidence if row.id == later.comparison.deltaId)
        self.assertEqual(delta.value, -1)

    def test_directional_conflict_must_cite_absolute_and_relative_performance_on_review(self):
        class Reader(Analyst):
            async def complete_json(self, system, payload):
                self.requests.append(payload)
                if not payload["toolResults"]:
                    return json.dumps(call("relative_window", benchmark="ARCX:SPY", sessions=20))
                pair, = payload["crossChecks"]
                refs = [payload["triggerRefs"][0], pair["refs"][1]]
                result = final(refs)
                if self.repair and payload.get("correction"):
                    result["reading"]["risks"][0] = {"text": pair["detail"], "evidenceIds": pair["refs"]}
                return json.dumps(result)

        self.engine.assets = ["XNAS:MU", "ARCX:SPY"]
        asyncio.run(self.engine.run("close", self.markets))
        task = next(item for item in self.scan() if item.origin.topic == "XNAS:MU")
        incomplete = self.run_task(task, Reader())
        self.assertEqual(incomplete.status, "needs_review", incomplete.limitations)
        self.assertIsNone(incomplete.reading)
        self.assertFalse(incomplete.crossChecks)
        reader = Reader(repair=True)
        result = self.run_task(task, reader)
        self.assertEqual(result.status, "completed", result.limitations)
        self.assertEqual([r.outcome for r in result.reviews], ["draft", "revise", "verified"])
        self.assertIn("crossChecks", reader.requests[-1]["correction"])
        comparisons = [row for row in reader.requests[1]["priceWindows"] if row["benchmark"] == "SPY"]
        self.assertEqual([row["sessions"] for row in comparisons], [1, 20])
        self.assertEqual(comparisons[0]["ref"], comparisons[1]["ref"])
        self.assertLess(comparisons[1]["startDate"], comparisons[0]["startDate"])
        self.assertEqual(comparisons[0]["endDate"], comparisons[1]["endDate"])
        check, = result.crossChecks
        self.assertEqual(check.kind, "relative_return")
        self.assertIn("上涨，但跑输同期基准", check.detail)
        by_id = {item.id: item for item in result.evidence}
        left, right = (by_id[ref] for ref in check.evidenceIds)
        self.assertGreater(left.value, 0)
        self.assertLess(right.value, 0)
        self.assertEqual(right.calculation.inputEvidenceIds[0], left.id)
        self.assertEqual(result.reading.risks[0].evidenceIds, check.evidenceIds)
        self.assertTrue(valid_finding(result))
        self.assertFalse(valid_finding(result.model_copy(update={"crossChecks": []})))
        check.detail = "两者均下跌"
        self.assertFalse(valid_finding(result))

    def test_benchmark_window_replays_every_matched_return_and_refuses_missing_sessions(self):
        self.engine.assets = ["XNAS:MU", "ARCX:SPY", "XNAS:QQQ"]
        report = asyncio.run(self.engine.run("close", self.markets))
        task = next(item for item in self.scan() if item.origin.topic == "XNAS:MU")
        investigation = prepare(self.store, task.origin, demo=True)
        self.assertIn("ARCX:SPY", investigation.benchmarks)
        registry = investigation.registry
        context = type("Context", (), {"scopes": frozenset({"public"})})()
        output = registry.call("relative_window", {"benchmark": "ARCX:SPY"}, context)
        self.assertEqual(output.status, "ok", output.error)
        relative, own, _, _, benchmark, _, _ = output.evidence
        self.assertAlmostEqual(relative.value, own.value - benchmark.value)
        self.assertEqual(relative.unit, "个百分点")
        self.assertEqual(relative.calculation.inputEvidenceIds, [own.id, benchmark.id])
        samples = relative.calculation.window.pairedReturns
        self.assertEqual(len(samples), 20)
        self.assertEqual(samples[-1].sessionDate, relative.eventDate)
        self.assertEqual(registry.call("relative_window", {"benchmark": "CRYPTO:BTC-USD"}, context).error,
                         "incompatible_benchmark")
        original = self.store.report_snapshot
        def with_gap(report_id, topic):
            snapshot = original(report_id, topic)
            if topic == "ARCX:SPY":
                snapshot.bars.pop(-4)
            return snapshot
        with patch.object(self.store, "report_snapshot", side_effect=with_gap):
            self.assertEqual(registry.call("relative_window", {"benchmark": "ARCX:SPY"}, context).error,
                             "incomplete_sessions")
        self.assertEqual(len(self.store.report_snapshot(report.id, "ARCX:SPY").bars), 252)

    def test_invalid_tool_value_fails_before_live_publication_even_if_the_model_accepts_it(self):
        self.report()
        task, = self.scan()
        investigation = prepare(self.store, task.origin, demo=True)
        original = investigation.registry.get("price_window")
        from backend.research_tools import RegisteredTool

        def altered(context, args):
            result = original.handler(context, args)
            result.evidence[0].value += 0.2
            return result

        investigation.registry = ResearchToolRegistry([
            RegisteredTool("price_window", "核对收盘", original.arguments, altered),
        ])
        with patch("backend.research_orchestrator.prepare", return_value=investigation):
            result = self.run_task(task)
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.reading)
        self.assertIn("停止发布", result.reviews[-1].detail)
        self.assertIsNone(self.store.latest_agent_finding())

    def test_adjacent_risk_windows_share_only_boundary_close_and_replay_rejects_wrong_sign_or_alignment(self):
        self.report(value=100)
        job, = self.scan()
        snapshot = self.store.report_snapshot(job.origin.reportId, job.origin.topic)
        prices = [100, 100, 80, 100, 100, 100, 90, 95, 100, 100, 100]
        for bar, close in zip(snapshot.bars[-11:], prices, strict=True):
            bar.open = bar.low = bar.high = bar.close = close

        class Regime(Analyst):
            async def complete_json(self, system, payload):
                self.requests.append(payload)
                if not payload["toolResults"]:
                    return json.dumps(call("risk_window", sessions=5, comparison="previous"))
                answer = final(["E1", "E5", "E6"], review=bool(payload.get("draft")))
                answer["reading"]["summary"][0]["text"] = "本期最大回撤变浅，日收益波动率较前期下降。"
                return json.dumps(answer)

        registry = prepare(self.store, job.origin, demo=True).registry
        context = type("Context", (), {"scopes": frozenset({"public"})})()
        reader = Regime()
        with patch.object(self.store, "report_snapshot", return_value=snapshot):
            result = self.run_task(job, reader)
            self.assertEqual(result.status, "completed", result.limitations)
            self.assertEqual(registry.call("risk_window", {"comparison": "next"}, context).error, "invalid_arguments")
            snapshot.bars.pop(-8)
            self.assertEqual(registry.call("risk_window", {"sessions": 5}, context).status, "ok")
            gap = registry.call("risk_window", {"sessions": 5, "comparison": "previous"}, context)
            self.assertEqual(gap.error, "incomplete_sessions")

        saved = self.store.agent_task(job.id)
        self.assertTrue(valid_finding(saved))
        self.assertEqual(saved.steps[0].arguments, {"sessions": 5, "comparison": "previous"})
        self.assertEqual(saved.steps[0].output["start"], saved.steps[0].output["previousEnd"])
        _, worst, _, vol, difference, vol_diff, prior, _, prior_vol, *observations = saved.evidence
        self.assertEqual([row.value for row in observations], prices)
        self.assertAlmostEqual(worst.value, -10)
        self.assertAlmostEqual(prior.value, -20)
        self.assertAlmostEqual(difference.value, 10)
        self.assertLess(vol_diff.value, 0)
        self.assertAlmostEqual(vol_diff.value, vol.value - prior_vol.value)
        self.assertEqual(vol_diff.unit, "个百分点")
        for response in reader.requests[1:]:
            table, = response["evidenceTables"]
            decoded = [table["common"] | dict(zip(table["columns"], values, strict=True)) for values in table["rows"]]
            self.assertEqual([row["value"] for row in decoded], prices)
            self.assertEqual([row["eventDate"] for row in decoded], [str(row.eventDate) for row in observations])
            self.assertEqual({row["ref"] for row in decoded + response["evidence"]},
                             {f"E{i}" for i in range(1, len(saved.evidence) + 1)})
            self.assertIn("formula", next(row for row in response["evidence"] if row["ref"] == "E5"))
        self.assertIn("变浅", reader.requests[1]["computedReadings"]["E5"])
        self.assertIn("降低", reader.requests[1]["computedReadings"]["E6"])
        self.assertEqual(difference.calculation.inputEvidenceIds, [worst.id, prior.id])
        self.assertEqual(set(worst.calculation.inputEvidenceIds) & set(prior.calculation.inputEvidenceIds),
                         {observations[5].id})
        for action in ("sign", "order", "alias", "overlap", "unit"):
            with self.subTest(action=action):
                wrong = saved.model_copy(deep=True)
                if action == "sign":
                    wrong.evidence[4].value *= -1
                elif action == "order":
                    wrong.evidence[5].calculation.inputEvidenceIds.reverse()
                elif action == "alias":
                    wrong.evidence[4].calculation.inputEvidenceIds[1] = prior_vol.id
                elif action == "overlap":
                    wrong.evidence[6].calculation.inputEvidenceIds[-1] = observations[6].id
                else:
                    wrong.evidence[5].unit = "%"
                self.assertFalse(valid_finding(wrong))

    def test_risk_window_measures_the_path_persists_and_excludes_raw_inputs_from_publication(self):
        self.report(value=117)
        task, = self.scan()
        registry = prepare(self.store, task.origin, demo=True).registry
        context = type("Context", (), {"scopes": frozenset({"public"})})()
        snapshot = self.store.report_snapshot(task.origin.reportId, task.origin.topic)
        values = [100, 120, 90, 110, 130, 117]
        for bar, close in zip(snapshot.bars[-6:], values, strict=True):
            bar.open = bar.low = bar.high = bar.close = close

        class RiskAnalyst(Analyst):
            async def complete_json(self, system, payload):
                self.requests.append(payload)
                if not payload["toolResults"]:
                    return json.dumps(call("risk_window", sessions=5))
                if not payload.get("correction") and not payload.get("draft"):
                    return json.dumps(final(["E1", "E5"]))
                return json.dumps(final(["E1", "E2", "E4"], review=bool(payload.get("draft"))))

        with patch.object(self.store, "report_snapshot", return_value=snapshot):
            result = self.run_task(task, RiskAnalyst())
            self.assertEqual(result.status, "completed", result.limitations)
            self.assertEqual([row.outcome for row in result.reviews], ["revise", "draft", "verified"])
            self.assertIn("对照", result.reviews[0].detail)
            self.assertEqual(registry.call("risk_window", {"sessions": 1}, context).error, "invalid_arguments")
            snapshot.bars[-1].close = snapshot.bars[-1].high = 119
            self.assertEqual(registry.call("risk_window", {"sessions": 5}, context).error, "snapshot_mismatch")
            self.assertEqual(registry.call("price_window", {"sessions": 5}, context).error, "snapshot_mismatch")
            snapshot.bars[-1].close = 117
            snapshot.bars.pop(-2)
            self.assertEqual(registry.call("risk_window", {"sessions": 5}, context).error, "incomplete_sessions")
        task = self.store.agent_task(task.id)
        _, worst, end, daily, *closes = task.evidence
        self.assertEqual([item.value for item in closes], values)
        self.assertAlmostEqual(worst.value, -25)
        self.assertAlmostEqual(end.value, -10)
        changes = [20, -25, 100 * 20 / 90, 100 * 20 / 110, -10]
        mean = sum(changes) / 5
        self.assertAlmostEqual(daily.value, (sum((x - mean) ** 2 for x in changes) / 4) ** .5)
        for result in (worst, end, daily):
            self.assertEqual(result.unit, "%")
            self.assertEqual(result.calculation.inputEvidenceIds, [row.id for row in closes])
        self.assertIn(str(closes[1].eventDate), worst.detail)
        self.assertIn(str(closes[2].eventDate), worst.detail)
        for index, field, value in (
            (1, "value", 0), (2, "value", -65), (3, "value", 1), (4, "value", 200),
            (5, "unit", "USDT"), (6, "eventDate", date(2026, 10, 1)),
        ):
            with self.subTest(index=index, field=field):
                corrupt = task.model_copy(deep=True)
                setattr(corrupt.evidence[index], field, value)
                self.store.save_agent_task(corrupt)
                self.assertEqual(self.store.agent_task(task.id).retryBlocked, "invalid_archive")
                self.assertIsNone(self.store.latest_agent_finding())
        self.store.save_agent_task(task)
        self.assertEqual(self.store.latest_agent_finding().id, task.id)

    def test_autopilot_and_report_filters_only_use_research_for_the_exact_report(self):
        earlier = self.report("first", value=110, session=date(2026, 11, 27))
        first, = self.scan()
        self.run_task(first, ConditionalAnalyst())
        latest = self.report("later", value=100, session=date(2026, 11, 30))
        follow, = self.scan()
        self.run_task(follow, ConditionalAnalyst())
        self.engine.automatic = False
        with TestClient(self.app) as client:
            dashboard = client.get("/api/v1/research/autopilot").raise_for_status().json()
            self.assertEqual(dashboard["reportResearch"]["reportId"], dashboard["reportId"])
            self.assertEqual(dashboard["reportId"], latest.id)
            current, = dashboard["reportResearch"]["items"]
            self.assertEqual((current["taskId"], current["updates"], current["checkResult"]), (follow.id, 2, "missed"))
            self.assertNotIn(follow.id, json.dumps(dashboard["notifications"]))
            self.assertNotIn("modelCalls", current)
            self.assertNotIn("evidence", current)
            params = {"compact": "true", "topicReport": earlier.id}
            monitor = client.get(ROOT + "/tasks", params=params).raise_for_status().json()
            self.assertIsNone(monitor["latestFinding"])
            original, = monitor["topics"]["items"]
            self.assertEqual((original["taskId"], original["updates"], original["checkResult"]), (first.id, 1, None))
            for extra in ({"topicReport": "unrelated"}, {"topicFilter": "missed"}):
                self.assertFalse(client.get(ROOT + "/tasks", params=params | extra).json()["topics"]["items"])
            conflict = client.get(ROOT + "/tasks", params=params | {"topicHistory": "XNAS:MU"})
            self.assertEqual((conflict.status_code, conflict.json()["detail"]), (422, "agent_topic_scope_conflict"))

    def test_topic_history_survives_queue_truncation_and_only_filters_host_checked_misses(self):
        self.report(value=110, session=date(2026, 11, 27))
        initial, = self.scan()
        self.run_task(initial, ConditionalAnalyst())
        self.report("lower", value=102)
        follow, = self.scan()
        outcome = self.run_task(follow, ConditionalAnalyst())
        self.assertEqual(outcome.comparison.result, "missed")
        self.assertEqual(auto.topic_page(self.store, "missed", 1).total, 1)
        for n in range(40):
            self.report(f"cancelled-{n}")
            extra, = self.scan()
            self.store.save_agent_task(extra.model_copy(update={"status": "cancelled"}))
        self.engine.automatic = False
        with TestClient(self.app) as client:
            self.assertEqual(auto.topic_page(self.store, "missed", 1).total, 0)
            params = {"compact": "true", "topicHistory": "XNAS:MU", "topicPage": 6}
            view = client.get(ROOT + "/tasks", params=params).raise_for_status().json()
            self.assertNotIn(follow.id, [row["id"] for row in view["tasks"]])
            history = view["topics"]
            self.assertEqual(history["outcomes"]["inspected"], 2)
            self.assertEqual([row["taskId"] for row in history["outcomes"]["items"]], [follow.id])
            self.assertEqual((history["history"], history["pages"], history["total"]), ("XNAS:MU", 6, 42))
            self.assertEqual([row["updates"] for row in history["items"]], [2, 1])
            self.assertEqual([row["checkResult"] for row in history["items"]], ["missed", None])
            filtered = client.get(ROOT + "/tasks", params=params | {"topicFilter": "missed"}).json()["topics"]
            self.assertEqual(filtered["page"], 1)
            self.assertEqual([row["taskId"] for row in filtered["items"]], [follow.id])
            self.assertNotIn("evidence", filtered["items"][0])
            other = client.get(ROOT + "/tasks", params=params | {"topicHistory": "XNAS:UNRELATED"}).json()["topics"]
            self.assertEqual(other["items"], [])
            self.assertFalse(other["outcomes"]["items"])

    def test_follow_up_learns_from_verified_pairs_only_and_later_results_do_not_change_prior_context(self):
        class Rolling(ConditionalAnalyst):
            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if reply["action"] == "final":
                    reply["tracking"]["watch"] = "price"
                    reply["tracking"]["condition"] = {"evidenceId": payload["testableRefs"][0], "direction": "higher"}
                return json.dumps(reply)

        results = []
        for day, value in ((24, 100), (25, 98), (27, 101), (30, 102)):
            self.report(str(day), value=value, session=date(2026, 11, day))
            task, = self.scan()
            model = Rolling()
            result = self.run_task(task, model)
            self.assertEqual(result.status, "completed", result.limitations)
            if day == 27:
                self.assertEqual(model.requests[0]["previous"]["priorChecks"], [
                    {"kind": "price", "expected": "higher", "observed": "lower", "result": "missed"},
                ])
                self.assertNotIn(results[1].id, json.dumps(model.requests))
            results.append(result)
        window = auto.topic_page(self.store, "all", 1, "XNAS:MU").outcomes
        self.assertEqual([item.result for item in window.items], ["met", "met", "missed"])
        recent = auto.run_quality(self.store)
        self.assertEqual(recent.unverifiedFollowUps, 0)
        self.assertEqual([item.result for item in recent.followUps], ["met", "met", "missed"])
        latest = recent.followUps[0]
        self.assertEqual((latest.referenceDirection, latest.observedDirection, latest.referenceValue),
                         ("higher", "higher", None))
        self.assertEqual((latest.sourceTaskId, latest.taskId), (results[2].id, results[3].id))
        self.assertEqual(latest.sourceEvidenceId, results[2].tracking.condition.evidenceId)
        self.assertEqual(latest.observedEvidenceId, results[3].comparison.deltaId)
        historic = prepare(self.store, results[2].origin, demo=True)
        self.assertEqual(historic.outcomes, results[2].priorOutcomes)
        self.assertEqual(len(historic.outcomes.items), 1)
        self.assertIsNone(self.store.agent_tasks(compact=True)[0].priorOutcomes)
        altered = results[1].model_copy(deep=True)
        next(item for item in altered.evidence if item.id == altered.comparison.deltaId).value = 222
        self.store.save_agent_task(altered)
        recalculated = auto.topic_page(self.store, "all", 1, "XNAS:MU").outcomes
        self.assertEqual([item.result for item in recalculated.items], ["met", "met"])
        # This narrower global view also requires a valid registration at the other end.
        recent = auto.run_quality(self.store)
        self.assertEqual(recent.unverifiedFollowUps, 1)
        self.assertEqual(recent.followUps, [latest])
        self.assertEqual(self.store.agent_task(results[2].id).priorOutcomes, historic.outcomes)

    def test_first_observation_after_a_pause_uses_the_revision_available_then_and_not_the_latest_price(self):
        # All four releases intentionally share the provider ID.
        self.report("same", session=date(2026, 11, 25), value=100)
        initial, = self.scan()
        self.run_task(initial, ConditionalAnalyst())
        revision = self.report("same", session=date(2026, 11, 25), value=110)
        first = self.report("same", session=date(2026, 11, 27), value=105)
        latest = self.report("same", session=date(2026, 11, 30), value=115)
        next_task, = self.scan()
        self.assertEqual(next_task.origin.reportId, latest.id)
        analyst = ConditionalAnalyst()
        result = self.run_task(next_task, analyst)
        self.assertEqual(result.status, "completed", result.limitations)
        check = result.comparison
        self.assertEqual(check.result, "missed")
        self.assertEqual(check.observedInReportId, first.id)
        self.assertEqual(check.revisedInReportId, revision.id)
        self.assertEqual(auto.run_quality(self.store).followUps, [])
        saved = {row.id: row for row in self.store.agent_task(result.id).evidence}
        self.assertEqual(saved["same"].value, 115)
        self.assertEqual(saved[check.condition.evidenceId].value, 110)
        self.assertEqual(saved[check.observedId].value, 105)
        self.assertEqual(saved[check.deltaId].value, -5)
        self.assertIn(100, [row.value for row in saved.values()])
        self.assertTrue({"same", check.condition.evidenceId, check.observedId} <= set(result.reading.summary[0].evidenceIds))
        payload = analyst.requests[0]
        self.assertTrue(payload["previous"]["comparison"]["earlierObservation"])
        self.assertTrue(payload["previous"]["comparison"]["revisedBaseline"])
        self.assertNotIn(first.id, json.dumps(payload))
        self.assertNotIn(revision.id, json.dumps(payload))

    def test_backdated_report_added_after_trigger_cannot_change_replay(self):
        self.report("first", value=105, session=date(2026, 11, 25))
        baseline, = self.scan()
        self.run_task(baseline, ConditionalAnalyst())
        self.now += timedelta(minutes=10)
        self.report("latest", value=115, session=date(2026, 11, 30))
        task, = self.scan()
        current = self.now
        self.now -= timedelta(minutes=6)
        self.report("backdated", value=99, session=date(2026, 11, 27))
        self.now = current
        result = self.run_task(task, ConditionalAnalyst())
        self.assertEqual(result.comparison.result, "met")
        self.assertEqual(result.comparison.observedId, "latest")
        investigation = prepare(self.store, task.origin, demo=True)
        context = type("Context", (), {"scopes": frozenset({"public"})})()
        history = investigation.registry.call("previous_observations", {}, context)
        self.assertNotIn("backdated", [row.id for row in history.evidence])

    def test_macro_window_uses_only_the_published_vintage_and_ignores_requeries(self):
        from backend.research_analysis import macro_marks
        from backend.research_sources import MacroPoint, _series

        base = self.report()

        def macro_report(vintage, newest):
            self.now += timedelta(minutes=1)
            run = self.store.claim("close", self.now, None, None)
            points = [MacroPoint(date=date(2026, month, 1), vintageDate=vintage, value=value)
                      for month, value in [(4, 3.7), (6, 3.9), (9, 4.1), (10, newest)]]
            batch = SourceBatch(macro=[_series("UNRATE", points)])
            marks, evidence = macro_marks(batch, self.now)
            report = base.model_copy(update={"id": run.id, "createdAt": self.now, "marks": marks, "evidence": evidence})
            self.store.finish(run, self.now, report=report, batch=batch)
            return report

        first = macro_report(date(2026, 11, 29), 4.2)
        task, = auto.scan(self.engine, self.now, 4, demo=False)
        self.assertEqual(task.origin.topic, "UNRATE")
        investigation = prepare(self.store, task.origin, demo=False)
        context = type("Context", (), {"scopes": frozenset({"public"})})()
        registry = investigation.registry
        measured = registry.call("macro_window", {"observations": 3}, context)
        self.assertEqual(measured.status, "ok", measured.error)
        delta, *points = measured.evidence
        self.assertAlmostEqual(delta.value, .5)
        self.assertEqual(delta.unit, "个百分点")
        self.assertEqual(delta.calculation.inputEvidenceIds, [points[-1].id, points[0].id])
        self.assertEqual(points[-1].id, first.marks[0].evidenceId)
        from backend.research_agent_calculations import valid_calculations

        indexed = {row.id: row for row in measured.evidence}
        self.assertTrue(valid_calculations(task, indexed))
        altered = delta.model_copy(update={"value": 0.03})
        self.assertFalse(valid_calculations(task, {**indexed, delta.id: altered}))
        self.assertEqual(registry.call("macro_window", {"observations": 6}, context).error, "missing_macro_history")
        self.store.save_agent_task(task.model_copy(update={"status": "cancelled"}))
        same = macro_report(date(2026, 11, 30), 4.2)
        self.assertNotEqual(first.marks[0].evidenceId, same.marks[0].evidenceId)
        self.assertFalse(auto.scan(self.engine, self.now, 4, demo=False))
        correction = macro_report(date(2026, 12, 1), 4.3)
        newer, = auto.scan(self.engine, self.now, 4, demo=False)
        self.assertEqual(newer.origin.reportId, correction.id)
        history = prepare(self.store, newer.origin, demo=False).registry.call("previous_observations", {}, context)
        self.assertEqual([row.value for row in history.evidence], [4.2])
        self.assertEqual(history.evidence[0].id, same.marks[0].evidenceId)
        self.assertEqual(registry.call("macro_window", {"observations": 3}, context), measured)
        corrupted = self.store.source_batch(first.id)
        corrupted.macro[0].observations[0].vintageDate = self.now.date() + timedelta(days=1)
        with patch.object(self.store, "source_batch", return_value=corrupted):
            self.assertEqual(registry.call("macro_window", {"observations": 3}, context).error, "snapshot_mismatch")
        with patch.object(self.store, "source_batch", return_value=self.store.source_batch(correction.id)):
            self.assertEqual(registry.call("macro_window", {"observations": 3}, context).error, "snapshot_mismatch")

    def test_screen_refresh_and_private_prediction_associations_are_not_market_news(self):
        from backend.research_investigation import trigger_version
        from backend.research_models import PolymarketAssociation, PolymarketEvidence

        item = EvidenceItem(id="screen", kind="fundamental", source="alphapilot", title="MU · 选股分",
                            eventDate=self.now.date(), publishedAt=self.now, value=65, instruments=["XNAS:MU"])
        refresh = item.model_copy(update={"eventDate": self.now.date() + timedelta(days=1), "id": "refresh"})
        self.assertEqual(trigger_version(refresh), trigger_version(item))
        refresh.value = 60
        self.assertNotEqual(trigger_version(refresh), trigger_version(item))
        market = PolymarketEvidence(conditionId="0x" + "1" * 64, marketEndUtc=None, rulesText="公开规则", association=None)
        quote = EvidenceItem(id="q", kind="probability", source="demo", title="合约", polymarket=market,
                             value=50, unit="%", observedAt=self.now)
        linked = quote.model_copy(deep=True)
        linked.id = "q2"
        linked.polymarket.association = PolymarketAssociation(instruments=["XNAS:MU"], reason="个人说明", status="confirmed")
        linked.detail = "个人说明"
        self.assertEqual(trigger_version(quote), trigger_version(linked))
        linked.observedAt += timedelta(minutes=1)
        linked.value += 2
        condition = AgentCondition(evidenceId=quote.id, direction="higher")
        self.assertEqual(compare_observation(condition, quote, [linked])[0].result, "met")
        linked.polymarket.rulesText = "修订后的规则"
        self.assertNotEqual(trigger_version(quote), trigger_version(linked))
        self.assertEqual(compare_observation(condition, quote, [linked])[0].result, "incomparable")

    def test_worker_recovery_and_manual_requeue_do_not_consume_the_next_transient_retry(self):
        self.report()
        task, = self.scan()
        # Two abandoned leases, then a failed run already exhausted its allowance.
        for i in range(2):
            self.store.claim_next_agent_task(f"lost-{i}", self.now, self.now, "local_model")
        claimed, request = self.store.claim_next_agent_task("manual", self.now, self.now + timedelta(minutes=1),
                                                            "local_model")
        request.maxRetries = 1
        failure = claimed.model_copy(update={"status": "failed", "automaticRetries": 1})
        self.assertTrue(self.store.save_agent_task(failure, request, owner="manual", lease_clock=lambda: self.now))
        replies = [call(), final(["E1", "E2"]), final(["E1", "E2"], review=True)]
        with model_server((503, b"temporarily unavailable"),
                          *[(200, completion(json.dumps(reply))) for reply in replies]) as server:
            self._chat_model(server)
            with TestClient(self.app) as client:
                result = client.post(ROOT + f"/tasks/{task.id}/retry").raise_for_status().json()
                self.assertEqual(result["automaticRetries"], 0)
                self.assertEqual(result["attempts"], 3)
                waiting = self._wait_for(lambda t: t.status == "queued" and t.nextRetryAt)
                self.assertEqual(waiting.automaticRetries, 1)
                self.assertEqual(waiting.attempts, 4)
                self.assertEqual(waiting.nextRetryAt, self.now + timedelta(seconds=1))
                self.assertEqual(auto.status(self.engine, self.now).blockedUntil, waiting.nextRetryAt)
                self.now += timedelta(seconds=2)
                completed = self._wait_for(lambda t: t.status == "completed")
                self.assertEqual((completed.attempts, completed.automaticRetries), (5, 1))
                self.assertEqual([entry.attempt for entry in completed.modelCalls], [4, 5, 5, 5])
