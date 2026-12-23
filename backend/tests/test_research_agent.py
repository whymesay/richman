"""Public-agent continuity, isolation and optional spend ceilings."""
from dataclasses import replace
from datetime import datetime, timedelta
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.app import create_app
from backend.demo import demo_brief
from backend.research_agent import Investigation
from backend.research_agent_series import comparable, history
from backend.research_agent_models import AgentTrace
from backend.research_agent_queue import missions, watched_sources
from backend.research_agent_web import SOFR_LATEST, TFF
from backend.research_claude import ClaudeConfig, ClaudeError, analyze, budget, cli_budget
from backend.research_limits import read_limits, set_limits
from backend.research_public import PublicBatch, reserve_csv
from backend.research_radar import tick
from backend.research_radar_feeds import Digest, _store, candidate, sources
from backend.research_radar_store import acquire, count, policy, update_policy
from backend.research_store import ResearchStore
from backend.research_models import AgentToolDefinition, EvidenceItem
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_tools import EmptyArguments, RegisteredTool, ResearchToolRegistry, ToolContext, ToolOutput, build_research_tool_registry
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, DemoPolymarket
from backend.research_usage import usage_detail
from backend.tests.test_research_claude import CONFIG, FACT, NOW, PACKET, result
from backend.tests.test_research_cftc import parse as tff, samples as position_samples
from backend.tests.test_research_funding import study_for


class _AgentExecutorModel:
    name = "fixture-agent"

    def __init__(self, *replies):
        self.replies = list(replies)

    async def complete_json(self, _system, _payload):
        return self.replies.pop(0)


class RegistryAndExecutorTest(TestCase):
    def test_registry_exposes_schemas_and_rejects_unknown_or_denied_tools(self):
        registry = ResearchToolRegistry()
        registry.register(RegisteredTool("public_probe", "测试工具", EmptyArguments,
                                         lambda _context, _args: ToolOutput(data={"ok": True})))
        registry.register(RegisteredTool("private_probe", "受限工具", EmptyArguments,
                                         lambda _context, _args: ToolOutput(data={"ok": True}), ("portfolio",)))
        definitions = registry.definitions()
        self.assertIsInstance(definitions[0], AgentToolDefinition)
        self.assertEqual([item.name for item in definitions], ["public_probe", "private_probe"])
        context = type("Context", (), {"scopes": frozenset({"public"}), "engine": None, "now": NOW})()
        self.assertEqual(registry.call("missing", {}, context).error, "unknown_tool")
        self.assertEqual(registry.call("private_probe", {}, context).error, "scope_denied")
        self.assertEqual(registry.call("public_probe", {"unexpected": 1}, context).error, "invalid_arguments")

    def test_executor_uses_tool_result_in_a_later_round_and_rewrites_evidence_ids(self):
        evidence = EvidenceItem(id="evidence-1", kind="macro", title="样例证据", source="fixture",
                                observedAt=NOW, value=1, unit="点")
        registry = ResearchToolRegistry()
        registry.register(RegisteredTool("public_probe", "读取样例证据", EmptyArguments,
                                         lambda _context, _args: ToolOutput(data={"value": 1}, evidence=[evidence])))
        model = _AgentExecutorModel(
            '{"action":"tools","toolCalls":[{"id":"call-1","name":"public_probe","arguments":{}}],"reading":null,"limitations":[]}',
            '{"action":"final","toolCalls":[],"reading":{"headline":"完成","summary":[{"text":"基于样例证据。","evidenceIds":["E1"]}],"risks":[],"nextChecks":[],"pendingJudgments":[]},"limitations":[]}',
        )
        result = asyncio.run(ResearchTaskExecutor(model, registry, type("Engine", (), {})(), timeout_seconds=10)
                             .run("检查样例", max_rounds=3, max_tool_calls=2))
        self.assertEqual(result.status, "completed")
        self.assertEqual((result.rounds, result.toolCalls), (2, 1))
        self.assertEqual(result.reading.summary[0].evidenceIds, ["evidence-1"])
        self.assertEqual(result.steps[0].tool, "public_probe")

    def test_headline_without_cited_support_needs_review(self):
        model = _AgentExecutorModel(json.dumps({
            "action": "final", "reading": {"headline": "趋势已确认", "summary": [], "risks": [], "nextChecks": []},
        }))
        result = asyncio.run(ResearchTaskExecutor(model, ResearchToolRegistry(), object()).run("趋势是否已确认？"))
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.reading)
        self.assertIn("缺少有证据支持的研究结论，需人工复核。", result.limitations)

    def test_executor_applies_one_timeout_budget_to_the_whole_task(self):
        class SlowModel:
            name = "slow-fixture"

            async def complete_json(self, _system, _payload):
                await asyncio.sleep(0.05)
                return '{"action":"final","toolCalls":[],"reading":null,"limitations":[]}'

        started = datetime.now()
        result = asyncio.run(ResearchTaskExecutor(SlowModel(), ResearchToolRegistry(), type("Engine", (), {})(),
                                                   timeout_seconds=0.01).run("超时检查"))
        self.assertEqual(result.status, "needs_review")
        self.assertIn("模型响应超过时间上限。", result.limitations)
        self.assertLess((datetime.now() - started).total_seconds(), 0.2)

    def test_registry_calls_async_prediction_tools_and_exposes_crypto_tools(self):
        service = PredictionMarkets(DemoPolymarket())

        class Engine:
            instruments = {}

        registry = build_research_tool_registry(Engine())
        names = {item.name for item in registry.definitions()}
        self.assertTrue({"list_crypto_instruments", "get_crypto_overview", "list_prediction_markets",
                         "get_prediction_market", "get_prediction_market_history"}.issubset(names))
        context = ToolContext(engine=Engine(), scopes=frozenset({"public"}), now=NOW, prediction_markets=service)
        listing = asyncio.run(registry.acall("list_prediction_markets", {"limit": 1}, context))
        self.assertEqual((listing.status, len(listing.evidence)), ("ok", 1))
        detail = asyncio.run(registry.acall("get_prediction_market", {"conditionId": DEMO_OPEN}, context))
        self.assertEqual((detail.status, detail.evidence[0].kind), ("ok", "probability"))
        invalid = asyncio.run(registry.acall("get_prediction_market", {"conditionId": "bad"}, context))
        self.assertEqual(invalid.error, "invalid_arguments")


class AgentEndpointTest(TestCase):
    def test_agent_endpoint_runs_prediction_tool_and_reopens_archived_task(self):
        model = _AgentExecutorModel(
            '{"action":"tools","toolCalls":[{"id":"call-1","name":"list_prediction_markets","arguments":{"limit":1}}],"reading":null,"limitations":[]}',
            '{"action":"final","toolCalls":[],"reading":{"headline":"预测市场核查完成","summary":[{"text":"已读取预测市场目录。","evidenceIds":["E1"]}],"risks":[],"nextChecks":[],"pendingJudgments":[]},"limitations":[]}',
        )
        with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "demo"}):
            app = create_app(interpret=demo_brief)
            with TestClient(app) as client:
                app.state.research.local_model = model
                tools = client.get("/api/v1/research/agent/tools")
                self.assertEqual(tools.status_code, 200)
                self.assertIn("list_prediction_markets", {item["name"] for item in tools.json()})
                response = client.post("/api/v1/research/agent/tasks", json={"question": "核查预测市场", "maxRounds": 2})
                self.assertEqual(response.status_code, 202, response.text)
                task = response.json()
                self.assertIn(task["status"], {"queued", "running"})
                with client.stream("GET", f"/api/v1/research/agent/tasks/{task['id']}/events") as events:
                    payloads = []
                    for line in events.iter_lines():
                        if line.startswith("data: "):
                            payloads.append(json.loads(line[6:]))
                            if payloads[-1]["status"] == "completed":
                                break
                self.assertEqual(payloads[-1]["steps"][0]["tool"], "list_prediction_markets")
                reopened = client.get(f"/api/v1/research/agent/tasks/{task['id']}")
                self.assertEqual(reopened.status_code, 200)
                self.assertEqual(reopened.json()["id"], task["id"])
                self.assertEqual(reopened.json()["status"], "completed")

    def test_agent_endpoint_cancels_a_running_task(self):
        class SlowModel:
            name = "slow-fixture"

            async def complete_json(self, _system, _payload):
                await asyncio.sleep(0.5)
                return '{"action":"final","toolCalls":[],"reading":null,"limitations":[]}'

        with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "demo"}):
            app = create_app(interpret=demo_brief)
            with TestClient(app) as client:
                app.state.research.local_model = SlowModel()
                response = client.post("/api/v1/research/agent/tasks", json={"question": "取消任务"})
                task_id = response.json()["id"]
                cancelled = client.post(f"/api/v1/research/agent/tasks/{task_id}/cancel")
                self.assertEqual((cancelled.status_code, cancelled.json()["status"]), (200, "cancelled"))


class InvestigationTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "public.sqlite3"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.now = NOW
        self.config = replace(CONFIG, daily=None, per_call=None, agent_enabled=True)
        with self.store.connect() as db:
            settings = policy(db)
            _store(db, "funding", NOW, "ok", timedelta(days=1),
                   Digest(funding=study_for([11, 12, 13])))
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 0}))
        self.curve(10)
        self.invoke = self.enterContext(patch("backend.research_agent.run_session", side_effect=self.run_agent))

    def curve(self, change):
        now = self.now.isoformat()
        fact = FACT.model_copy(update={"value": change, "date": self.now.date() - timedelta(days=1)})
        data = PublicBatch(fingerprint="sample", facts=[fact])
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('treasury',?,?,'ok',?,?)",
                       (now, now, now, data.model_dump_json()))

    def run_agent(self, config, prompt, instructions, schema, exchange, *, native):
        self.assertNotIn("https:", prompt)
        self.assertFalse(native)
        self.assertIsNone(config.per_call)
        previous = '"prior":"curve"' in prompt
        answer = exchange("previous" if previous else "evidence", "curve")
        self.assertNotIn("url", str(answer))
        self.assertEqual(answer["watchable"], ["X1"])
        if previous:
            self.assertEqual(answer["prior"]["value"], 10)
            self.assertEqual(answer["facts"][0]["value"], 7)
            self.assertNotIn("初期观察", prompt)
        self.assertEqual(exchange("evidence", "private-note"), {"status": "not_available"})
        self.assertEqual(exchange("web_fetch", "http://127.0.0.1"), {"status": "not_available"})
        payload = result(num_turns=3)
        payload["structured_output"].update(
            observation={"text": "隔夜融资压力上升。", "refs": ["E1", "E2", "E3", "E56"]},
            comparison={"text": "复核结果。" if previous else "初期观察。", "refs": ["E3", "X1"]},
            verdict="unresolved", watchRef="X1", trigger="increase")
        return payload

    def check(self):
        return tick(self.store, lambda: self.now, config=self.config)

    def test_previous_includes_only_same_vintage_compared_public_facts(self):
        from backend.research_agent import Continuation
        from backend.research_agent_models import AgentEvidence
        from backend.research_agent_series import aligned_companions, companions
        from types import SimpleNamespace
        watch = AgentEvidence(ref="X1", topic="curve", fact=FACT)
        peer = AgentEvidence(ref="X2", topic="curve",
                             fact=FACT.model_copy(update={"label": "两年期", "basis": "名义", "value": 4}))
        ignored = peer.model_copy(update={"ref": "X3", "topic": "funding"})
        other = peer.model_copy(update={"ref": "X4"})
        trace = SimpleNamespace(evidence=[watch, peer, ignored, other],
                                comparison=SimpleNamespace(refs=["E1", "X1", "X2", "X3"]))
        links = companions(trace, watch)
        self.assertEqual(links, (peer,))
        today = FACT.model_copy(update={"date": FACT.date + timedelta(days=1), "value": 13})
        current = peer.fact.model_copy(update={"date": today.date, "value": 5})
        revised = today.model_copy(update={"value": 12})
        for facts in ([today, peer.fact], [revised, current], [today, current, current],
                      [today, current.model_copy(update={"filed": today.date})],
                      [today, current.model_copy(update={"unit": "%"})]):
            row, = aligned_companions(links, FACT, today, facts)
            self.assertIsNone(row.current)
        session = Investigation(self.store, acquire(self.store, NOW), lambda: NOW, PACKET,
                                {"curve": PACKET.model_copy(update={"facts": [current, today]})},
                                prior=Continuation(report="a"*32, watch=watch, peers=links, trigger="change"))
        data = session.exchange("previous", "curve")
        self.assertEqual(data["prior"]["primary"], "X1")
        self.assertEqual(data["prior"]["paired"], [{"ref": "X2", "priorValue": 4}])
        self.assertEqual([f["value"] for f in data["facts"]], [13, 5])
        self.assertNotIn("https", str(data))
        self.assertNotIn("a"*32, str(data))

    def test_extended_investigation_keeps_progress_receipts_and_reopens(self):
        from backend.research_agent_models import MAX_AGENT_STEPS, MAX_AGENT_TURNS
        from backend.research_agent_queue import tool_activity
        from backend.research_claude import read_saved
        from backend.research_radar_feeds import RequestPlan

        def investigate(config, prompt, instructions, schema, exchange, *, native):
            payload = self.run_agent(config, prompt, instructions, schema, exchange, native=native)
            for _ in range(1, MAX_AGENT_STEPS):
                self.assertEqual(exchange("evidence", "curve")["watchable"], ["X1"])
            self.assertEqual(exchange("evidence", "curve"), {"status": "not_available"})
            payload["num_turns"] = MAX_AGENT_TURNS + 1
            return payload

        self.invoke.side_effect = investigate
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            task, = missions(db, self.now)
            self.assertEqual(len(task.progress), MAX_AGENT_STEPS)
            plan = RequestPlan(flexibleLeft=2, released=0, nextRelease=None)
            self.assertEqual(tool_activity(db, self.now, plan).steps[0].calls, MAX_AGENT_STEPS)
            raw = db.execute("SELECT id,started,packet,result FROM claude_research_call WHERE id=?",
                             (task.reportId,)).fetchone()
            trace = read_saved(raw)[1].agent
            self.assertEqual(len(trace.steps), MAX_AGENT_STEPS)
            self.assertEqual(len(trace.evidence), 1)
            self.assertEqual(trace.turns, MAX_AGENT_TURNS + 1)

    def test_live_steps_visible_before_completion_and_after_invalid_result(self):
        def partial(config, prompt, instructions, schema, exchange, *, native):
            self.assertEqual(exchange("evidence", "private.invalid"), {"status": "not_available"})
            exchange("evidence", "curve")
            with self.store.connect() as db:
                task, = missions(db, self.now)
                self.assertEqual(task.state, "running")
                self.assertEqual([(s.tool, s.topic, s.observations) for s in task.progress],
                                 [("evidence", "curve", 1)])
            return result(num_turns=2, structured_output={})

        self.invoke.side_effect = partial
        self.assertEqual(self.check(), "failed")
        with self.store.connect() as db:
            task, = missions(db, self.now)
            self.assertEqual(task.state, "failed")
            self.assertEqual(task.failureStage, "structure")
            self.assertEqual((task.model, task.inputTokens, task.estimatedUsd), ("vendor/actual-model", 1024, .02416))
            self.assertEqual(task.progress[0].outcome, "snapshot")
            self.assertNotIn("private.invalid", task.model_dump_json())

    def test_opportunity_checks_its_own_direction_and_never_replays_prose(self):
        def research(config, prompt, instructions, schema, exchange, *, native):
            previous = '"prior":"curve"' in prompt
            if previous:
                self.assertIn('"priorExpectation":"decrease"', prompt)
                self.assertNotIn("负债重定价", prompt)
            response = self.run_agent(config, prompt, instructions, schema, exchange, native=native)
            if not previous:
                response["structured_output"]["opportunity"] = dict(
                    hypothesis="负债重定价可能缓解融资压力。", expected="decrease",
                    alternative="利差收窄也可能来自经济预期走弱。")
            return response

        self.invoke.side_effect = research
        self.assertEqual(self.check(), "ready")
        from types import SimpleNamespace
        from backend.research_radar_api import dashboard
        engine = SimpleNamespace(public_store=self.store, now=lambda: self.now, radar_enabled=True, aihot_enabled=False, local_impact_available=False,
                                 integrations=SimpleNamespace(values={"RICHMAN_RADAR_ENABLED": "1"}))
        with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "live"}):
            case, = dashboard(engine, queue="opportunity").events
            self.assertNotEqual(case.lead.direction, "opportunity")
            self.assertEqual(case.result.agent.opportunity.expected, "decrease")
        self.now += timedelta(days=1)
        self.curve(7)
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            from backend.research_claude import read_saved
            last, first = missions(db, self.now)
            self.assertEqual(first.opportunity.expected, "decrease")
            self.assertEqual(first.checkpoint.direction, "decrease")
            self.assertFalse(first.checkpoint.matched)
            report = db.execute("SELECT id,started,packet,result FROM claude_research_call WHERE id=?",
                                (last.reportId,)).fetchone()
            self.assertEqual(read_saved(report)[1].agent.priorExpectation, "decrease")

    def test_zero_confirmation_waits_through_improvement_then_wakes_once_after_restart(self):
        from types import SimpleNamespace
        from backend.research_radar_api import _inbox

        def research(config, prompt, instructions, schema, exchange, *, native):
            previous = '"prior":"curve"' in prompt
            if previous:
                data = exchange("previous", "curve")
                self.assertEqual(data["prior"]["confirmation"], "crossZero")
                self.assertEqual(data["prior"]["boundary"], 0)
                self.assertTrue(data["prior"]["testMet"])
                self.assertEqual(data["firstUpdate"]["value"], 7)
                self.assertNotIn("倒挂", prompt)
                reply = result(num_turns=3)
                reply["structured_output"].update(
                    observation={"text": "隔夜融资压力上升。", "refs": ["E1", "E2", "E3", "E56"]},
                    comparison={"text": "利差已经转负。", "refs": ["E3", "X1"]},
                    verdict="challenges", watchRef="X1", trigger="increase", opportunity="conflict")
                return reply

            def inspect(action, topic):
                data = exchange(action, topic)
                if topic == "curve":
                    self.assertEqual(data["tests"]["X1"]["crossZero"], "decrease")
                return data
            reply = self.run_agent(config, prompt, instructions, schema, inspect, native=native)
            reply["structured_output"]["opportunity"] = dict(
                hypothesis="倒挂可能伴随长端融资条件改善。", expected="decrease", confirmation="crossZero",
                alternative="短端利率上升同样能压缩利差。")
            return reply

        self.invoke.side_effect = research
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(days=1)
        for value in (7, 0):
            self.now += timedelta(minutes=2)
            self.curve(value)
            self.assertIsNone(self.check())
            with self.store.connect() as db:
                study, = missions(db, self.now)
                self.assertEqual(study.state, "waiting")
                self.assertIsNone(study.reviewAfter)
                self.assertEqual(study.checkpoint.fact.value, value)
                notice = _inbox(SimpleNamespace(now=lambda: self.now, radar_enabled=True), db).latest[0]
                self.assertIn("同向但未过线", notice.title)
        self.assertEqual(self.invoke.call_count, 1)
        self.store.close()
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.now += timedelta(minutes=2)
        self.curve(-1)
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            child, parent = missions(db, self.now)
            self.assertEqual(child.previousId, parent.reportId)
            self.assertEqual([r.fact.value for r in parent.changes], [-1, 0, 7])
            from backend.research_claude import read_saved
            raw = db.execute("SELECT id,started,packet,result FROM claude_research_call WHERE id=?", (child.reportId,)).fetchone()
            self.assertEqual(read_saved(raw)[1].agent.priorConfirmation, "crossZero")

    def test_range_confirmation_preserves_boundaries_and_negative_evidence(self):
        from types import SimpleNamespace
        from backend.research_agent_models import Opportunity, WatchRange, valid_test
        from backend.research_agent_queue import _needs_review
        span = WatchRange.from_facts([FACT.model_copy(update={"date": NOW.date()-timedelta(days=i), "value": v})
                                     for i, v in enumerate((10, 15, 8, 12))])
        idea = Opportunity(hypothesis="资金供给增加", expected="increase", confirmation="outsideRange",
                           alternative="也可能反映需求走弱")
        self.assertFalse(valid_test(idea, FACT, None))
        self.assertTrue(valid_test(idea, FACT, span))
        trace = SimpleNamespace(opportunity=idea, watchRange=span)
        for v, direction, ready in [(10, "unchanged", False), (11, "increase", False), (15, "increase", False),
                                    (16, "increase", True), (9, "decrease", True)]:
            check = SimpleNamespace(direction=direction, fact=FACT.model_copy(update={"value": v}))
            self.assertEqual(_needs_review(check, trace), ready)
        self.assertFalse(valid_test(idea.model_copy(update={"confirmation": "crossZero"}), FACT, span))

    def test_opportunity_screen_requires_a_choice_and_archives_a_gap_without_a_buy_signal(self):
        import json
        from types import SimpleNamespace
        from backend.research_agent_models import AgentForm
        from backend.research_radar_api import dashboard, _inbox

        def research(*args, **kwargs):
            self.assertIn("opportunity", json.loads(args[3])["required"])
            reply = self.run_agent(*args, **kwargs)
            reply["structured_output"]["opportunity"] = "timing"
            AgentForm.model_validate(reply["structured_output"])
            return reply

        self.invoke.side_effect = research
        self.assertEqual(self.check(), "ready")
        engine = SimpleNamespace(public_store=self.store, now=lambda: self.now, radar_enabled=True, aihot_enabled=False, local_impact_available=False,
                                 integrations=SimpleNamespace(values={"RICHMAN_RADAR_ENABLED": "1"}))
        with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "live"}), self.store.connect() as db:
            task, = missions(db, self.now)
            self.assertIsNone(task.opportunity)
            self.assertEqual(task.opportunityGap, "timing")
            self.assertEqual(_inbox(engine, db).latest[0].brief.review.opportunityGap, "timing")
            self.assertEqual(dashboard(engine, queue="opportunity").events, [])
            self.assertEqual(dashboard(engine).events[0].result.agent.opportunityGap, "timing")
        self.assertEqual(self.invoke.call_count, 1)

    def test_screening_reasons_are_local_and_old_gaps_still_parse(self):
        from backend.research_agent_models import Opportunity, opportunity_gap, ScreenGap
        from pydantic import TypeAdapter
        self.assertEqual(TypeAdapter(ScreenGap).validate_python("excluded"), "excluded")
        idea = {"hypothesis": "净买入回升可能缓解融资压力。", "alternative": "净卖出也可能只是季末结算。",
                "expected": "increase"}
        Opportunity.model_validate(idea)
        for text, reason in [("保证收益", "tradeTerms"), ("回升百分之5", "quantified"),
                             ("https://private.invalid", "quantified"), (idea["hypothesis"], "sameExplanation")]:
            bad = {**idea, "alternative": text}
            self.assertEqual(opportunity_gap(bad), reason)
            with self.assertRaises(ValueError):
                Opportunity.model_validate(bad)
        self.assertEqual(opportunity_gap("excluded"), "ideaFormat")
        self.assertEqual(opportunity_gap({"unknown": "private.invalid"}), "ideaFormat")
        self.assertIsNone(opportunity_gap(None))

    def test_optional_idea_is_not_required_for_an_otherwise_valid_report(self):
        def research(*args, **kwargs):
            payload = self.run_agent(*args, **kwargs)
            payload["structured_output"]["opportunity"] = dict(
                hypothesis="立即买入并加仓", expected="increase", alternative="尚需核实")
            return payload

        self.invoke.side_effect = research
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            task, = missions(db, self.now)
            self.assertIsNone(task.opportunity)
            self.assertEqual(task.opportunityGap, "tradeTerms")
            self.assertIsNone(task.failureStage)
            self.assertEqual(task.watchTopic, "curve")
            from types import SimpleNamespace
            from backend.research_radar_api import _inbox
            notice = _inbox(SimpleNamespace(now=lambda: self.now, radar_enabled=True), db).latest[0]
            self.assertEqual(notice.brief.watch.baseline, task.watch)
            self.assertEqual(notice.brief.watch.trigger, task.trigger)
            self.assertIsNone(notice.brief.watch.supplement)
            self.assertNotIn("立即买入", db.execute("SELECT result FROM claude_research_call").fetchone()[0])

    def test_quantitative_prose_rejected_without_saving_offending_text(self):
        def research(*args, **kwargs):
            payload = self.run_agent(*args, **kwargs)
            payload["structured_output"]["observation"]["text"] = "购买力增加了9876%"
            return payload

        self.invoke.side_effect = research
        self.assertEqual(self.check(), "failed")
        with self.store.connect() as db:
            task, = missions(db, self.now)
            self.assertEqual(task.failureStage, "prose")
            self.assertNotIn("购买力", db.execute("SELECT result FROM claude_research_call").fetchone()[0])
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 1)

    def test_offline_gateway_queues_without_attempt_then_resumes(self):
        import socket
        from backend.research_claude import gateway_reachable
        with socket.socket() as local:
            local.bind(("127.0.0.1", 0))
            address = "http://127.0.0.1:" + str(local.getsockname()[1])
            self.config = replace(self.config, provider_env={"ANTHROPIC_BASE_URL": address})
            self.assertFalse(gateway_reachable(self.config))
            self.assertEqual(self.check(), "offline")
            self.invoke.assert_not_called()
            with self.store.connect() as db:
                self.assertEqual(db.execute("SELECT model_state FROM radar_event").fetchone()[0], "offline")
                for name in ("claude_research_call", "radar_agent_run", "radar_debit"):
                    self.assertEqual(db.execute("SELECT count(*) FROM " + name).fetchone()[0], 0)
            local.listen()
            self.now += timedelta(minutes=2)
            self.assertEqual(self.check(), "ready")
            self.invoke.assert_called_once()
            conn, _ = local.accept()
            with conn:
                conn.settimeout(.5)
                self.assertEqual(conn.recv(1), b"")

    def test_restart_and_counterevidence_wakes_one_child(self):
        self.assertEqual(self.check(), "ready")
        self.store.close()
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.now += timedelta(days=1)
        self.assertIsNone(self.check())
        self.curve(7)
        self.now += timedelta(minutes=2)
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(days=1)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            current, earlier = missions(db, self.now)
            self.assertEqual(earlier.checkpoint.direction, "decrease")
            self.assertFalse(earlier.checkpoint.matched)
            self.assertEqual(current.previousId, earlier.reportId)
            self.assertEqual(current.tools, ["previous"])
            self.assertEqual((current.state, earlier.state), ("waiting", "resumed"))
            self.assertEqual(usage_detail(db, self.now.date().replace(day=1), self.now).models[0].overLimit, 0)

    def test_previous_returns_only_same_metric_frozen_public_memory(self):
        from backend.research_claude import read_saved
        history = []

        def research(config, prompt, instructions, schema, exchange, *, native):
            previous = '"prior":"curve"' in prompt
            data = exchange("previous" if previous else "evidence", "curve")
            if previous:
                series = data["priorSeries"]
                self.assertEqual(set(series[0]), {"date", "value", "verdict", "trigger"})
                self.assertNotIn("旧报告原文", str(data) + prompt)
                history.append([p["value"] for p in series])
            payload = result(num_turns=3)
            payload["structured_output"].update(
                observation={"text": "隔夜融资压力上升。", "refs": ["E1", "E2", "E3", "E56"]},
                comparison={"text": "旧报告原文。", "refs": ["E3", "X1"]},
                verdict="unresolved", watchRef="X1", trigger="change")
            return payload

        self.invoke.side_effect = research
        self.assertEqual(self.check(), "ready")
        for value in (7, 11, 14, 13, 10):
            self.now += timedelta(days=1)
            self.curve(value)
            self.assertEqual(self.check(), "ready")
        self.assertEqual(history, [[10], [7, 10], [11, 7, 10], [14, 11, 7, 10], [13, 14, 11, 7]])
        with self.store.connect() as db:
            record = db.execute("SELECT id,started,packet,result FROM claude_research_call ORDER BY started DESC LIMIT 1").fetchone()
            self.assertEqual([v.value for v in read_saved(record)[1].agent.priorSeries], history[-1])

    def position_watch(self, long=28):
        raw = position_samples()
        raw[0].update(lev_money_positions_long=str(long))
        stamp = self.now.isoformat()
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('cftc',?,?,'ok',?,?)",
                       (stamp, stamp, stamp, tff(raw).model_dump_json()))

    def propose(self, config, prompt, instructions, schema, exchange, *, native):
        self.assertIn('"investigate":["positions"]', prompt)
        data = exchange("evidence", "positions")
        self.assertIn("X3", data["pursuable"])
        self.assertEqual(data["facts"][2]["value"], 8)
        answer = result(num_turns=3)
        answer["structured_output"].update(
            observation={"text": "隔夜融资压力上升。", "refs": ["E1", "E2", "E3", "E56"]},
            comparison={"text": "杠杆资金增仓，另查是否由空头回补造成。", "refs": ["E3", "X3"]},
            verdict="unresolved", watchRef="X3", trigger="increase", pursueRef="X3")
        return answer

    def test_new_topic_persists_and_references_the_exact_observation(self):
        self.position_watch()
        self.invoke.side_effect = self.propose
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            original, = missions(db, self.now)
            self.assertEqual(original.pursueTopic, "positions")
        self.store.close()
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)

        def investigate(config, prompt, instructions, schema, exchange, *, native):
            self.assertIn('"origin":"E7"', prompt)
            self.assertNotIn(original.reportId, prompt)
            self.assertNotIn("回补造成", prompt)
            self.assertNotIn('"investigate":', prompt)
            side = exchange("evidence", "tff.13874A")
            self.assertEqual(side["facts"][5]["value"], 8)
            payload = result(num_turns=3)
            payload["structured_output"].update(
                observation={"text": "杠杆资金净仓增加。", "refs": ["E7"]},
                comparison={"text": "多头变动可解释净变化。", "refs": ["E7", "X5", "X6"]},
                verdict="unresolved", watchRef="X5", trigger="decrease")
            return payload

        self.invoke.side_effect = investigate
        self.now += timedelta(minutes=2)
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            child, first = missions(db, self.now)
            self.assertEqual(child.proposedBy, first.reportId)
            self.assertEqual(child.eventId, first.pursueEvent)
            self.assertIsNone(child.previousId)
            self.assertEqual([child.state, first.state], ["waiting", "waiting"])

    def sector_feed(self, missing=False, revised=0):
        from backend.research_public import international_flows, _flow_facts
        from backend.tests.test_research_tic import table
        from backend.research_tic import TicSegment
        feed = international_flows(table(["2026-10", "2026-09", "2026-08", "2026-07"]), NOW.date())
        for i, row in enumerate(feed.flows):
            if i != 3 or not missing:
                row.segments = [TicSegment(code="99990", name="境外官方机构",
                                           categories=[x.model_copy() for x in row.categories])]
            for cell in row.categories:
                cell.netPurchases *= -2000 if i else 1500 + revised
        feed.facts = _flow_facts(feed.flows)
        stamp = self.now.isoformat()
        with self.store.connect() as db:
            db.execute("DELETE FROM radar_source WHERE source='funding'")
            db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('tic',?,?,'ok',?,?)",
                       (stamp, stamp, stamp, feed.model_dump_json()))

    def test_real_yield_rolling_trigger_counts_paired_sessions_across_holidays(self):
        from backend.research_real_rates import _block, _pair
        from backend.research_agent_queue import _checkpoint
        from backend.research_agent_models import AgentEvidence
        end = NOW.date()
        a, b = _pair(end - timedelta(days=7), 4, 2, True), _pair(end, 4, 2.05, True)
        past = _block(b, a, 5)[1]
        future = _block(_pair(end + timedelta(days=10), 4, 2.15, True), b, 5)[1]
        watch = AgentEvidence(topic="realRates", ref="X1", fact=past)
        frame = PACKET.model_copy(update={"facts": [future]})
        step = _checkpoint(watch, "increase", frame, NOW + timedelta(days=10))
        self.assertTrue(step.matched)
        self.assertFalse(comparable(past, future.model_copy(update={"start": future.date - timedelta(days=4)})))
        self.assertFalse(comparable(past, future.model_copy(update={"basis": "近 20 个配对间隔 · TIPS 实际平价收益率"})))

    def test_identical_treasury_observations_have_one_baseline_and_only_x_markers(self):
        from backend.research_agent_queue import group_baselines
        from backend.research_agent_series import observation_key
        from backend.research_public import treasury_url
        from types import SimpleNamespace
        curve = FACT.model_copy(update=dict(label="美国10 年期国债收益率", unit="%", basis="名义平价收益率",
                                            value=4.2, url=treasury_url(NOW.year)))
        other = curve.model_copy(update={"label": "10 年期名义收益率"})
        key = observation_key("curve", curve)
        self.assertEqual(key, observation_key("realRates", other))
        for change in ({"value": 4.21}, {"url": None}, {"label": "10 年期实际收益率"},
                       {"date": NOW.date()}, {"basis": "实际"}, {"unit": "bp"}):
            self.assertNotEqual(key, observation_key("realRates", other.model_copy(update=change)))

        def task(topic, row, state="waiting"):
            return SimpleNamespace(watchTopic=topic, watch=row, state=state, sharedBaselineId=None,
                                   startedAt=NOW, eventId=topic, reportId=topic + "-report")

        rows = [task("curve", curve), task("realRates", other), task("curve", curve, "ended")]
        group_baselines(rows)
        self.assertEqual([r.sharedBaselineId for r in rows], ["curve-report", "curve-report", None])
        snapshot = PACKET.model_copy(update={"facts": [curve, FACT]})
        session = Investigation(self.store, acquire(self.store, NOW), lambda: NOW, PACKET,
                                {"curve": snapshot}, tracked={observation_key("realRates", other)})
        data = session.exchange("evidence", "curve")
        self.assertEqual(data["alreadyWatched"], ["X1"])
        self.assertNotIn("report", str(data))
        self.assertNotIn("https:", str(data))

    def test_sector_turn_attaches_once_to_watch_and_keeps_roles_separate(self):
        def inspect(config, prompt, instructions, schema, exchange, *, native):
            self.assertIn("sectorRule", prompt)
            rows = exchange("evidence", "ticSectors")
            self.assertFalse(rows["watchable"])
            self.assertEqual([f["value"] for f in rows["facts"]],
                             [-30000, -20, -29980, 120000, -60, 120060])
            self.assertEqual(exchange("evidence", "curve")["watchable"], ["X7"])
            answer = result(num_turns=4)
            answer["structured_output"].update(
                observation={"text": "境外长期证券转为净卖出。", "refs": ["E1", "E4", "E17"]},
                comparison={"text": "交易逆转主要来自其他投资者，须再核对期限利差。",
                            "refs": ["E1", "X2", "X3", "X6", "X7"]},
                verdict="unresolved", watchRef="X7", trigger="increase")
            return answer
        self.sector_feed()
        self.invoke.side_effect = inspect
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT json_extract(payload,'$.level') FROM radar_event "
                                        "WHERE family='flows'").fetchall(), [("watch",)])
            self.assertEqual(db.execute("SELECT count(*) FROM radar_flow_split").fetchone(), (1,))
            from backend.research_radar_store import inbox_rows
            key, published, stamp = db.execute("""SELECT e.id,a.published,e.updated FROM radar_event e
                JOIN radar_agent_run a ON a.id=e.call_id WHERE e.family='flows'""").fetchone()
            self.assertEqual(stamp, published)
            after = self.now + timedelta(seconds=5)
            for delta in (0, 2500):
                changed = (datetime.fromisoformat(published) + timedelta(microseconds=delta)).isoformat()
                db.execute("UPDATE radar_event SET updated=? WHERE id=?", (changed, key))
                notice = next(r for r in inbox_rows(db, after) if r[0] == key)
                self.assertEqual((notice[1], notice[3], notice[5]), (changed, "ready", 1))
            db.execute("UPDATE radar_event SET seen=? WHERE id=?", (after.isoformat(), key))
            self.assertNotIn(key, [r[0] for r in inbox_rows(db, after)])
        self.now += timedelta(minutes=3)
        self.sector_feed(revised=1)
        self.check()
        self.assertEqual(self.invoke.call_count, 1)

    def test_no_sector_inference_from_missing_or_late_observations(self):
        self.sector_feed(missing=True)
        self.check()
        self.now += timedelta(minutes=3)
        self.sector_feed()
        self.check()
        self.invoke.assert_not_called()
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM radar_flow_split").fetchone(), (0,))

    def test_revised_alert_invalidates_the_proposal(self):
        self.position_watch()
        self.invoke.side_effect = self.propose
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(minutes=2)
        self.position_watch(29)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 1)

    def test_failed_review_waits_for_a_new_observation_and_keeps_the_last_success(self):
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(days=1)
        self.curve(7)
        self.invoke.side_effect = lambda *args, **kwargs: result(num_turns=2, structured_output={})
        self.assertEqual(self.check(), "failed")
        self.store.close()
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        self.curve(11)
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        with self.store.connect() as db:
            failed, first = missions(db, self.now)
            self.assertEqual((failed.state, first.state), ("failed", "waiting"))
            self.assertEqual(first.failedThrough, NOW.date())
            self.assertEqual(first.watch.value, 10)
            self.assertIn("treasury", watched_sources(db, self.now, self.config))
        self.assertEqual(self.invoke.call_count, 2)
        self.now += timedelta(days=1)
        self.curve(7)
        self.invoke.side_effect = self.run_agent
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            current, failed, first = missions(db, self.now)
            self.assertEqual([current.state, failed.state, first.state], ["waiting", "failed", "resumed"])
            self.assertEqual(current.previousId, first.reportId)
            self.assertEqual(failed.previousId, first.reportId)
            self.assertIsNone(first.failedThrough)
            for task in current, failed, first:
                self.assertEqual(task.studyCost.model_dump(), dict(
                    calls=3, published=2, unpriced=0, estimatedUsd=0.07248))
            db.execute("UPDATE claude_research_call SET actual_micros=NULL WHERE id=?", (failed.reportId,))
            cost = missions(db, self.now)[0].studyCost
            self.assertEqual((cost.unpriced, cost.estimatedUsd), (1, 0.04832))
            self.assertEqual(current.watch.value, 7)
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 3)

    def test_earlier_paid_single_shot_counts_once_and_reuse_is_free(self):
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            base, = missions(db, self.now)
            for i, charged in enumerate([base.eventId, "other"], 1):
                name = f"{i:032x}"
                stamp = (self.now - timedelta(minutes=i)).isoformat()
                db.execute("""INSERT INTO claude_research_call(id,cache_key,started,reserved_micros,actual_micros,state)
                              VALUES(?,?,?,0,19000,'ok')""", (name, name, stamp))
                db.execute("INSERT INTO radar_debit VALUES(?,?,'model',?,?)", (name, stamp[:10], charged, name))
            cost = missions(db, self.now)[0].studyCost
            self.assertEqual((cost.calls, cost.published, cost.estimatedUsd), (2, 2, 0.04316))

    def test_active_baseline_and_lifetime_cost_outlive_history_page(self):
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            base, = missions(db, self.now)
            parent = base.reportId
            for n in range(101):
                call = f"{n:032x}"
                self.now += timedelta(minutes=1)
                stamp = self.now.isoformat()
                db.execute("""INSERT INTO claude_research_call(id,cache_key,started,reserved_micros,actual_micros,state)
                              VALUES(?,?,?,0,1000,'claude_invalid_response')""", (call, call, stamp))
                db.execute("""INSERT INTO radar_agent_run(id,event,started,parent,mode)
                              VALUES(?,?,?,?,'automatic')""", (call, base.eventId, stamp, parent))
                db.execute("INSERT INTO radar_agent_basis VALUES(?,?,?)", (call, base.reportId, (NOW.date() - timedelta(days=101-n)).isoformat()))
                parent = call
            all_rows = missions(db, self.now)
            self.assertEqual(len(all_rows), 101)
            self.assertEqual(all_rows[-1].reportId, base.reportId)
            self.assertEqual(all_rows[-1].state, "waiting")
            self.assertEqual(all_rows[-1].studyCost.estimatedUsd, 0.12516)
            self.assertEqual(all_rows[-1].studyCost.calls, 102)

    def test_flat_first_scan_is_kept_separate_from_a_same_day_revision(self):
        from backend.research_claude import read_saved

        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            db.execute("UPDATE radar_event SET seen=updated")
        self.now += timedelta(days=1)
        self.curve(10)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 1)
        with self.store.connect() as db:
            first, = missions(db, self.now)
            self.assertIsNone(first.detectedAt)
            self.assertEqual(first.firstObservation.direction, "unchanged")
            self.assertEqual(first.state, "waiting")
            self.assertFalse(db.execute("SELECT 1 FROM radar_event WHERE seen IS NULL").fetchone())

        def revision(config, prompt, instructions, schema, exchange, *, native):
            def inspect(tool, key):
                received = exchange(tool, key)
                if tool == "previous":
                    self.assertEqual(received["firstUpdate"], {"date": NOW.date().isoformat(), "value": 10})
                return received
            return self.run_agent(config, prompt, instructions, schema, inspect, native=native)

        self.invoke.side_effect = revision
        self.now += timedelta(minutes=2)
        self.curve(7)
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            latest, prev = missions(db, self.now)
            self.assertEqual(prev.firstObservation.fact.value, 10)
            self.assertEqual(prev.checkpoint.fact.value, 7)
            record = db.execute("SELECT id,started,packet,result FROM claude_research_call WHERE id=?",
                                (latest.reportId,)).fetchone()
            self.assertEqual(read_saved(record)[1].agent.firstUpdate.value, 10)

    def test_reversal_and_return_to_baseline_with_no_repeated_submission(self):
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyCalls": 0}))
        self.now += timedelta(days=1)
        stages = []
        for value in (7, 6, 6, 15, 10):
            self.now += timedelta(minutes=2)
            self.curve(value)
            self.assertIsNone(self.check())
            with self.store.connect() as db:
                study, = missions(db, self.now)
                unread, = db.execute("SELECT seen IS NULL FROM radar_event WHERE id=?", (study.eventId,)).fetchone()
                stages.append((study.state, study.checkpoint.direction, unread))
                db.execute("UPDATE radar_event SET seen=updated WHERE id=?", (study.eventId,))
        self.assertEqual(stages, [("changed", "decrease", 1), ("changed", "decrease", 0),
                                  ("changed", "decrease", 0), ("changed", "increase", 1),
                                  ("waiting", "unchanged", 1)])
        self.assertEqual([row.fact.value for row in study.changes], [10, 15, 6, 7])
        self.assertIsNone(study.reviewAfter)
        update_policy(self.store, settings.model_copy(update={"revision": self.revision()}))
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 1)

    def revision(self):
        with self.store.connect() as db:
            return policy(db).revision

    def test_treasury_futures_can_wake_funding_study_with_unchanged_primary(self):
        def deposit(days):
            stamp = self.now.isoformat()
            batch = tff(position_samples(days), self.now.date())
            with self.store.connect() as db:
                db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('cftc',?,?,'ok',?,?)",
                           (stamp, stamp, stamp, batch.model_dump_json()))

        def respond(config, prompt, instructions, schema, exchange, *, native):
            resume = '"secondWatch":' in prompt
            self.assertIn('"transmission":', prompt)
            main = exchange("previous" if resume else "evidence", "curve")
            self.assertEqual(main["facts"][0]["value"], 10)
            tool = exchange("evidence", "tff.043602")
            row = next(r for r in tool["facts"] if r["label"].endswith("资管机构多头"))
            self.assertIn(row["ref"], next(p["secondary"] for p in tool["crossWith"] if "X1" in p["primary"]))
            self.assertEqual(row["value"], 114 if resume else 108)
            answer = result(num_turns=4)
            answer["structured_output"].update(
                observation={"text": "融资利差扩大。", "refs": ["E1", "E2", "E3", "E56"]},
                comparison={"text": "核对国债期货资管多头。", "refs": ["E3", "X1", row["ref"]]},
                crossWatch={"ref": row["ref"], "trigger": "increase"},
                verdict="unresolved", watchRef="X1", trigger="increase")
            return answer

        self.invoke.side_effect = respond
        deposit((8, 1))
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        deposit((14, 8, 1))
        self.now += timedelta(minutes=2)
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            db.execute("BEGIN")
            latest, old = missions(db, self.now, store=self.store)
            self.assertEqual(latest.recoveredTopic, "tff.043602")
            self.assertEqual(latest.previousId, old.reportId)
            self.assertEqual(latest.watch.value, 10)

    def test_second_watch_triggers_one_review_without_primary_change(self):
        from backend.tests import test_research_reserves as h41
        from backend.research_claude import read_saved

        def deposit(delta, growth=0, revised=False):
            with patch.object(h41, "END", h41.END + timedelta(weeks=delta)):
                raw = h41.data().replace(b"6749679,", f"{6749679+growth},".encode())
                if not delta and not revised:
                    raw = raw.replace(b"6749678,", b"6749679,")
                data = reserve_csv(raw, self.now.date())
            stamp = self.now.isoformat()
            with self.store.connect() as db:
                db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('h41',?,?,'ok',?,?)",
                           (stamp, stamp, stamp, data.model_dump_json()))

        def session(config, prompt, instructions, schema, exchange, *, native):
            resume = '"secondWatch":' in prompt
            main = exchange("previous" if resume else "evidence", "curve")
            self.assertEqual(main["facts"][0]["value"], 10)
            linked = exchange("evidence", "reserves")
            self.assertIn("X2", next(pair["secondary"] for pair in linked["crossWith"] if "X1" in pair["primary"]))
            second = linked["facts"][0]
            self.assertEqual(second["ref"], "X2")
            answer = result(num_turns=4)
            answer["structured_output"].update(
                observation={"text": "隔夜融资压力上升。", "refs": ["E1", "E2", "E3", "E56"]},
                comparison={"text": "与资产规模交叉核查。", "refs": ["E3", "X1", "X2"]},
                crossWatch={"ref": "X2", "trigger": "increase"},
                verdict="unresolved", watchRef="X1", trigger="increase")
            return answer

        self.invoke.side_effect = session
        deposit(-1)
        self.assertEqual(self.check(), "ready")
        self.store.close()
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        with self.store.connect() as db:
            db.execute("BEGIN")
            task, = missions(db, self.now, store=self.store)
            self.assertEqual(task.crossWatch.topic, "reserves")
            self.assertIn("h41", watched_sources(db, self.now, self.config))
        for args in [(-1, 10), (0, 10, True), (0, -2), (0, 0)]:
            self.now += timedelta(minutes=2)
            deposit(*args)
            self.assertIsNone(self.check())
        self.now += timedelta(minutes=2)
        deposit(0, 20)
        from types import SimpleNamespace
        from backend.research_radar_api import _inbox
        engine = SimpleNamespace(now=lambda: self.now, radar_enabled=True)
        with self.store.connect() as db:
            initial = policy(db)
        update_policy(self.store, initial.model_copy(update={"dailyCalls": 0}))
        self.assertIsNone(self.check())
        with self.store.connect() as db:
            db.execute("BEGIN")
            pending, = missions(db, self.now, store=self.store)
            self.assertEqual((pending.state, pending.crossWatch.receivedAt), ("changed", self.now))
            alert = _inbox(engine, db).latest[0]
            self.assertEqual(alert.state, "agentCross")
            self.assertIn("第二跟踪条件触发", alert.title)
            self.assertIsNone(alert.brief.review)
            self.assertIn("6,749,699", alert.brief.evidence)
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from backend.research_backup import _copy_public
            with TemporaryDirectory() as folder:
                saved = Path(folder) / "alerts.db"
                _copy_public(db, saved)
                recovered = ResearchStore(saved)
                try:
                    with recovered.connect() as copy:
                        self.assertEqual(_inbox(engine, copy).latest[0].brief.evidence, alert.brief.evidence)
                finally:
                    recovered.close()
            stopped = policy(db)
        update_policy(self.store, stopped.model_copy(update={"dailyCalls": initial.dailyCalls}))
        self.now += timedelta(minutes=2)
        self.assertEqual(self.check(), "ready")
        self.now += timedelta(minutes=2)
        self.assertIsNone(self.check())
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            db.execute("BEGIN")
            current, previous = missions(db, self.now, store=self.store)
            self.assertEqual((current.previousId, previous.state), (previous.reportId, "resumed"))
            self.assertIsNone(previous.checkpoint)
            row = db.execute("SELECT id,started,packet,result FROM claude_research_call WHERE id=?",
                             (current.reportId,)).fetchone()
            _, report, _ = read_saved(row)
            self.assertIn("第二条件触发后复核", _inbox(engine, db).latest[0].title)
            self.assertEqual(report.agent.crossUpdate.ref, "X2")
            self.assertEqual(report.agent.crossUpdate.baseline.date, h41.END - timedelta(weeks=1))

    def test_deferred_public_request_resumes_only_after_verified_evidence(self):
        from backend.tests.test_research_reserves import data
        from backend.research_radar_store import inbox_rows

        def session(config, prompt, instructions, schema, exchange, *, native):
            resume = '"recovered":"reserves"' in prompt
            exchange("previous" if resume else "evidence", "curve")
            if resume:
                numbers = exchange("evidence", "reserves")
                self.assertEqual(numbers["facts"][0]["ref"], "X2")
            else:
                self.assertIn('"missing":', prompt)
                self.assertEqual(exchange("web_fetch", "reserves")["status"], "queued")
            answer = result(num_turns=3)
            answer["structured_output"].update(
                observation={"text": "隔夜融资压力上升。", "refs": ["E1", "E2", "E3", "E56"]},
                comparison={"text": "核对准备金。" if resume else "等待补证。",
                            "refs": ["E3", "X1", "X2"] if resume else ["E3", "X1"]},
                verdict="unresolved", watchRef="X1", trigger="increase")
            return answer

        self.invoke.side_effect = session
        with self.store.connect() as db:
            settings = policy(db)
        self.assertEqual(settings.reviewHours, 0)
        update_policy(self.store, settings.model_copy(update={"reviewHours": 24}))
        self.assertEqual(self.check(), "ready")
        self.store.close()
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        with self.store.connect() as db:
            prior, = missions(db, self.now)
            self.assertEqual(prior.sourceRequest.topic, "reserves")
            self.assertIsNone(prior.sourceRequest.receivedAt)
            self.assertIn("h41", watched_sources(db, self.now, self.config))
            self.assertEqual(count(db, self.now, "data"), 0)
        for imported in (True, False):
            self.now += timedelta(minutes=2)
            batch = reserve_csv(data(), self.now.date())
            batch.historicalImport = imported
            stamp = self.now.isoformat()
            with self.store.connect() as db:
                db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('h41',?,?,'ok',?,?)",
                           (stamp, stamp, stamp, batch.model_dump_json()))
            self.assertIsNone(self.check())
            with self.store.connect() as db:
                task, = missions(db, self.now)
                self.assertEqual(task.sourceRequest.receivedAt is None, imported)
                if not imported:
                    self.assertEqual(next(iter(inbox_rows(db, self.now)))[3], "agentSupplied")
        self.now += timedelta(days=1)
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            task, old = missions(db, self.now)
            self.assertEqual(task.previousId, old.reportId)
            self.assertEqual(task.tools, ["previous", "evidence"])
            self.assertEqual(self.invoke.call_count, 2)

    def test_active_dependency_gets_a_turn_only_when_due_and_budgeted(self):
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            self.assertEqual(watched_sources(db, NOW, self.config), {"treasury"})
            items = {s.key: s for s in sources(db, NOW)}
            def order(key, hours):
                return items[key].model_copy(update={"dueAt": NOW + timedelta(hours=hours), "checkedAt": NOW})

            feeds = [order("grid", 4), order("treasury", -1), order("tips", -6)]
            from backend.research_radar_activity import forecast, NAMES
            self.assertEqual(candidate(db, NOW, 16, feeds, config=self.config), "treasury")
            for enabled, expected in ((True, "treasury"), (False, "tips")):
                config = replace(self.config, agent_enabled=enabled)
                projected = forecast(db, NOW, 16, feeds, policy(db).model_copy(update={"dailyRequests": 16}),
                                     False, config=config)
                self.assertEqual(projected, ("ready", NAMES[expected], NOW))
            self.assertIsNone(candidate(db, NOW, 0, feeds, config=self.config))
            self.assertEqual(candidate(db, NOW, 16, [*feeds, order("grid", 0)], config=self.config), "treasury")
            self.assertEqual(candidate(db, NOW, 16, [feeds[0], order("treasury", 1), feeds[2]], config=self.config), "tips")
            self.assertEqual(candidate(db, NOW, 16, [*feeds[:2], order("tips", -14)], config=self.config), "tips")
            self.assertEqual(watched_sources(db, NOW + timedelta(days=200), self.config), set())

    def test_unlimited_default_and_optional_period_cap(self):
        defaults = ClaudeConfig.from_settings({})
        self.assertEqual((defaults.per_call, defaults.daily, defaults.monthly), (None, None, None))
        self.assertEqual(cli_budget(defaults), [])
        with self.store.connect() as db:
            self.assertIsNone(policy(db).dailyCalls)
            settings = read_limits(db)
            settings.limits.dailyMicros = 24160
            set_limits(db, settings)
        with patch("backend.research_claude._invoke", return_value=result()) as runner:
            analyze(self.store, self.config, PACKET, self.now)
            self.assertEqual(cli_budget(runner.call_args.args[0]), ["--max-budget-usd", "0.02416"])
            with self.assertRaisesRegex(ClaudeError, "claude_daily_limit"):
                analyze(self.store, self.config, PACKET.model_copy(update={"purpose": "radar"}), self.now)
        with self.store.connect() as db:
            ledger = budget(db, self.config, self.now)
            self.assertEqual(ledger.estimatedTodayUsd, .02416)
            self.assertEqual(ledger.reservedUsd, .02416)

    def test_comparison_must_follow_a_returned_anchor_and_replay_its_inputs(self):
        facts = [FACT.model_copy(update={"date": FACT.date - timedelta(days=i), "value": v, "unit": "%"})
                 for i, v in enumerate((10, 7, 2, 8, 5))]
        packet = PACKET.model_copy(update={"facts": facts})
        session = Investigation(self.store, acquire(self.store, NOW), lambda: NOW, PACKET, {"curve": packet})
        self.assertEqual(session.exchange("trajectory", "X1")["status"], "not_available")
        self.assertEqual(session.exchange("evidence", "curve")["watchable"], ["X1"])
        audit = session.exchange("trajectory", "X1")
        self.assertEqual(audit["comparison"], dict(change=3, changeUnit="个百分点", priorMedian=6,
                                                   priorLow=2, priorHigh=8, sample=4, position="above"))
        self.assertEqual(audit["watchable"], ["X1"])
        self.assertNotIn("url", str(audit))
        payload = result(num_turns=3)
        payload["structured_output"].update(
            comparison={"text": "最新读数偏高。", "refs": ["E1", "X1", "X2"]},
            verdict="unresolved", watchRef="X1", trigger="change")
        _, trace = session.finish(payload)
        self.assertEqual((trace.watchRange.low, trace.watchRange.high), (2, 10))
        legacy = trace.model_copy(update={"watchRange": None})
        self.assertEqual(legacy.frozen_range(), trace.watchRange)
        changed = trace.model_dump(mode="json")
        changed["watchRange"]["high"] = 20
        with self.assertRaises(ValueError):
            AgentTrace.model_validate(changed)
        changed = trace.model_dump(mode="json")
        changed["steps"][-1]["series"]["change"] = 7
        with self.assertRaises(ValueError):
            AgentTrace.model_validate(changed)

    def test_prospective_range_notified_once_per_crossing_and_used_by_previous(self):
        from backend.research_agent_queue import watch_range
        from backend.research_claude import read_saved

        self.assertEqual(self.check(), "ready")
        self.now += timedelta(minutes=2)
        with self.store.connect() as db:
            row = db.execute("SELECT id,started,packet,result FROM claude_research_call").fetchone()
            answer = read_saved(row)[1]
            self.assertIsNone(answer.agent.watchRange)
            watch = answer.agent.evidence[0].fact
            facts = [watch.model_copy(update={"date": watch.date-timedelta(days=i), "value": v})
                     for i, v in enumerate([10, 8, 11, 9])]
            packet = PACKET.model_copy(update={"facts": facts})
            later = watch.model_copy(update={"date": NOW.date()})
            self.assertIsNone(watch_range(db, answer, self.now, packet=packet.model_copy(update={"facts": [later, *facts]})))
            window = watch_range(db, answer, self.now, packet=packet)
            self.assertEqual((window.registeredAt, window.low, window.high), (self.now, 8, 11))
            self.assertIsNone(read_saved(row)[1].agent.watchRange)
            self.assertEqual(window, missions(db, self.now)[0].watchRange)
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyCalls": 0}))
        self.now += timedelta(days=1)
        for value, alert in [(9, True), (8, False), (7, True), (6, False), (8, True), (7, True)]:
            self.now += timedelta(minutes=2)
            self.curve(value)
            self.check()
            with self.store.connect() as db:
                latest = db.execute("SELECT detected FROM radar_agent_run WHERE id=?", (answer.id,)).fetchone()[0]
                self.assertEqual(latest == self.now.isoformat(), alert, value)
                self.assertEqual(missions(db, self.now)[0].watchRange, window)
        self.assertEqual(self.invoke.call_count, 1)
        update_policy(self.store, settings.model_copy(update={"revision": self.revision()}))
        self.now += timedelta(minutes=2)

        def inspect(config, prompt, instructions, schema, exchange, **kwargs):
            def tools(tool, key):
                response = exchange(tool, key)
                if tool == "previous":
                    self.assertEqual(response["originalRange"]["latestPosition"], "below")
                    self.assertNotIn("url", str(response["originalRange"]))
                return response
            return self.run_agent(config, prompt, instructions, schema, tools, **kwargs)

        self.invoke.side_effect = inspect
        self.assertEqual(self.check(), "ready")
        with self.store.connect() as db:
            latest = db.execute("SELECT id,started,packet,result FROM claude_research_call ORDER BY started DESC").fetchone()
            self.assertEqual(read_saved(latest)[1].agent.priorRange, window)

    def test_history_refuses_mixed_periods_and_unordered_revisions(self):
        quarterly = FACT.model_copy(update={"start": FACT.date - timedelta(days=90)})
        half = FACT.model_copy(update={"start": FACT.date - timedelta(days=180)})
        self.assertFalse(comparable(quarterly, half))
        self.assertFalse(comparable(quarterly, FACT))
        self.assertEqual(history(FACT, [FACT, FACT.model_copy(update={"value": 19})]), [])

    def test_reserve_comparison_keeps_exact_wednesdays_and_separates_policy_move(self):
        from backend.research_funding import parse_funding
        from backend.research_radar_signals import capital
        from backend.research_reserve_funding import capture, packet_for, read
        from backend.tests.test_research_reserves import data, END
        from backend.tests.test_research_funding import sample

        body = data().replace(b"2026-12-16,6749679,2919473.0", b"2026-12-16,6749679,2819473.0")
        packet = PACKET.model_copy(update={"focus": "reserves", "facts": reserve_csv(body, NOW.date()).facts})
        lead = capital("reserves", packet)
        rates = sample([3, 2])
        iorb = {d: 3.9 if d < END else 4.15 for d in rates}
        rates[END - timedelta(days=7)] = 3.91
        study = parse_funding(rates, iorb, NOW.date())
        with self.store.connect() as db:
            missing = {k: v for k, v in rates.items() if k != END}
            capture(db, lead, NOW, parse_funding(missing, iorb, NOW.date()), NOW)
            self.assertIsNone(read(db, lead, NOW, NOW))
            capture(db, lead, NOW, study, NOW)
            capture(db, lead, NOW, study_for([17, 18]), NOW + timedelta(hours=1))
            from backend.research_agent import collect
            from backend.research_radar import _merge
            from backend.research_public import FeedBatch
            _merge(db, [lead], {}, NOW)
            snapshot = read(db, lead, NOW, NOW)
            basis = packet_for(snapshot)
            catalog = collect(self.store, FeedBatch(self.store, db, NOW), "reserves", NOW, lead=lead)
            self.assertEqual(catalog["reserveFunding"], basis)
            self.assertEqual([r.value for r in basis.facts], [27, 25, 2, 1, 3])
            self.assertIsNone(read(db, lead, NOW + timedelta(seconds=1), NOW + timedelta(hours=1)))
            db.execute("UPDATE radar_reserve_funding SET payload=replace(payload, '2026-12-09','2026-12-08')")
            self.assertIsNone(read(db, lead, NOW, NOW))
        agent = Investigation(self.store, acquire(self.store, NOW), lambda: NOW, packet, {"reserveFunding": basis})
        reply = agent.exchange("evidence", "reserveFunding")
        self.assertEqual(len(reply["facts"]), 5)
        self.assertEqual(reply["watchable"], [])

    def test_monthly_treasury_grant_pins_date_field_and_meter(self):
        from backend.research_agent_web import options
        from backend.research_claude import Packet
        from backend.research_real_rates import SUBJECT, _pair, real_rate_facts
        day = NOW.date() - timedelta(days=1)
        facts = real_rate_facts([_pair(day-timedelta(days=i), 4, 2, True) for i in reversed(range(6))], day)
        packet = Packet(subject=SUBJECT, focus="realRates", facts=facts, demo=False)
        docs = options(packet, {}, NOW)
        self.assertEqual([d.topic for d in docs], ["tipsOfficial", "yieldOfficial"])
        self.assertEqual([d.observation for d in docs], [day, day])
        self.assertIn("field_tdr_date_value_month=202612", docs[0].url)
        self.assertIn("TC_10YEAR", docs[0].question)
        self.assertIn("BC_10YEAR", docs[1].question)
        self.assertIn(day.isoformat(), docs[0].question)
        self.assertEqual(options(packet, {}, NOW + timedelta(days=7)), [])
        self.assertEqual(options(packet, {}, NOW - timedelta(days=2)), [])
        for edit in ({"url": "https://other.example/"}, {"value": 9}, {"basis": "personal"}):
            altered = packet.model_copy(deep=True)
            altered.facts[1] = altered.facts[1].model_copy(update=edit)
            self.assertEqual(options(altered, {}, NOW), [])
        with self.store.connect() as db:
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 16}))
        session = Investigation(self.store, acquire(self.store, NOW), lambda: NOW, packet, {}, documents=docs)
        self.assertIn("treasuryRule", session.prompt)
        for wrong in (docs[0].url + "#b", docs[0].url[:-1] + "1", docs[1].url + "&x=1"):
            self.assertFalse(session.exchange("PreToolUse", wrong)["allow"])
        self.assertTrue(session.exchange("PreToolUse", docs[0].url)["allow"])
        session.exchange("PostToolUse", docs[0].url)
        self.assertEqual((session.steps[0].officialDate, session.steps[0].refs), (day, []))
        self.assertFalse(session.exchange("PreToolUse", docs[1].url)["allow"])
        with self.store.connect() as db:
            self.assertEqual(usage_detail(db, NOW.date().replace(day=1), NOW).sources[0].source, "tips")

    def test_issuer_release_must_match_index_and_only_one_can_be_read(self):
        from backend.research_agent_web import SOFR, options
        from backend.research_public import micron_report
        from backend.tests.test_research_micron import ARCHIVE, DAY, URL, fixture

        url = ARCHIVE[DAY.replace(month=11, day=30)]
        packet = PACKET.model_copy(update={"focus": "quality", "subject": "XNAS:MU",
                                           "facts": micron_report(fixture(), url, DAY).facts})
        self.assertIsNone(packet.evidence_issue(NOW))
        self.assertEqual(options(packet.model_copy(update={"demo": True}), {}, NOW), [])
        forged = packet.model_copy(deep=True)
        for fact in forged.facts:
            fact.url = URL
        self.assertEqual(options(forged, {}, NOW), [])
        docs = options(packet, {"MU.quality": packet, "funding": PACKET}, NOW)
        self.assertEqual([d.topic for d in docs], ["ir.MU", SOFR.topic])
        with self.store.connect() as db:
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 16}))
        token = acquire(self.store, NOW)
        session = Investigation(self.store, token, lambda: NOW, packet, {}, documents=docs)
        self.assertIn(url, session.prompt)
        for wrong in (URL, url + "?other=1", url + "#untrusted"):
            self.assertFalse(session.exchange("PreToolUse", wrong)["allow"])
        self.assertEqual(session.exchange("PreToolUse", url), {"allow": True, "prompt": docs[0].question})
        self.assertFalse(session.exchange("PostToolUse", SOFR.url)["allow"])
        self.assertEqual(session.steps[0].outcome, "unavailable")
        session.exchange("PostToolUse", url)
        self.assertEqual((session.steps[0].topic, session.steps[0].refs), ("ir.MU", []))
        self.assertFalse(session.exchange("PreToolUse", SOFR.url)["allow"])
        self.assertFalse(Investigation(self.store, token, lambda: NOW, PACKET, {}, native=True)
                         .exchange("PreToolUse", SOFR.url)["allow"])
        with self.store.connect() as db:
            self.assertEqual(usage_detail(db, NOW.date().replace(day=1), NOW).sources[0].source, "micron_ir")

    def test_native_grid_webfetch_only_matches_original_six_hours_and_daily_meter(self):
        from backend.research_grid import grid_facts, load_signal
        from backend.research_agent_web import document
        from backend.tests.test_research_grid import series

        midnight = NOW.replace(hour=1)
        facts = grid_facts(load_signal(series(24, -14, midnight), midnight))
        primary = PACKET.model_copy(update={"focus": "grid", "facts": facts, "demo": False})
        doc = document(primary)
        self.assertIn("&start=2026-12-17T20&end=2026-12-18T01&length=12", doc.url)
        self.assertIsNone(document(primary.model_copy(update={"demo": True})))
        with self.store.connect() as db:
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 16}))
        token = acquire(self.store, NOW)
        session = Investigation(self.store, token, lambda: NOW, primary, {}, native=True)
        for wrong in (doc.url.replace("PJM", "MISO"), doc.url.replace("T20", "T19"), doc.url + "&start=0"):
            self.assertFalse(session.exchange("PreToolUse", wrong)["allow"])
        self.assertTrue(session.exchange("PreToolUse", doc.url)["allow"])
        session.exchange("PostToolUse", doc.url)
        self.assertEqual((session.steps[0].topic, session.steps[0].refs), ("pjmOfficial", []))
        self.assertFalse(Investigation(self.store, token, lambda: NOW, PACKET, {}, native=True)
                         .exchange("PreToolUse", SOFR_LATEST)["allow"])
        with self.store.connect() as db:
            self.assertEqual(usage_detail(db, NOW.date().replace(day=1), NOW).sources[0].source, "eia930")

    def test_native_cftc_contract_is_pinned_and_shares_the_web_daily_allowance(self):
        raw = position_samples()
        raw[0].update(lev_money_positions_long="28")
        doc = TFF["13874A"]
        packet = PACKET.model_copy(update={"focus": "positions", "facts": tff(raw).facts})
        with self.store.connect() as db:
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 16}))
        token = acquire(self.store, NOW)
        session = Investigation(self.store, token, lambda: NOW, packet, {}, native=True)
        self.assertIn(doc.url, session.prompt)
        for url in (SOFR_LATEST, TFF["133741"].url, doc.url + "&x=1", doc.url.replace("$limit=1", "$limit=9")):
            self.assertFalse(session.exchange("PreToolUse", url)["allow"])
        self.assertEqual(session.exchange("PreToolUse", doc.url), {"allow": True, "prompt": doc.question})
        session.exchange("PostToolUse", doc.url)
        self.assertEqual((session.steps[0].topic, session.steps[0].refs), ("tff.13874A", []))
        other = Investigation(self.store, token, lambda: NOW, PACKET, {}, native=True)
        self.assertFalse(other.exchange("PreToolUse", SOFR_LATEST)["allow"])
        with self.store.connect() as db:
            self.assertEqual(count(db, NOW, "data"), 1)
            self.assertEqual(db.execute("SELECT source_key,attempts FROM public_request_usage").fetchall(),
                             [("cftc:webfetch", 1)])

    def test_failed_or_skipped_public_refresh_cannot_confirm_cached_data(self):
        from backend.research_public import SyncReceipt
        token = acquire(self.store, NOW)
        for outcome, requests, expected in [
            ("failed", 1, "unavailable"), ("superseded", 1, "unavailable"), ("failed", 0, "limited"),
        ]:
            session = Investigation(self.store, token, lambda: NOW, PACKET, {"curve": PACKET})
            receipt = SyncReceipt(outcome=outcome, requests=requests, bodyBytes=0)
            with patch("backend.research_agent.sources", return_value=[
                    type("Source", (), {"key": "treasury", "dueAt": NOW})]), patch(
                    "backend.research_radar_feeds.next_source", return_value="treasury"), patch(
                    "backend.research_radar_feeds.refresh_feed", return_value=receipt):
                answer = session.exchange("web_fetch", "curve")
                self.assertEqual((answer["status"], answer["facts"]), (expected, []))
                self.assertEqual(session.exchange("evidence", "curve")["status"], "snapshot")

    def test_tool_activity_counts_each_slot_once_even_for_incomplete_sessions(self):
        from backend.research_agent_queue import _log, tool_activity
        from backend.research_radar_feeds import RequestPlan
        plan = RequestPlan(flexibleLeft=2, released=0, nextRelease=None)
        earlier = NOW - timedelta(days=1)
        with self.store.connect() as db:
            db.execute("INSERT INTO radar_agent_run(id,event,started,mode) VALUES('run','a',?,'initial')",
                       (earlier.isoformat(),))
        _log(self.store, "run", lambda: earlier, 1, "previous", "curve", "snapshot", 1)
        _log(self.store, "run", lambda: NOW, 2, "web_fetch", "curve", "pending", 0)
        _log(self.store, "run", lambda: NOW, 2, "web_fetch", "curve", "snapshot", 4)
        _log(self.store, "run", lambda: NOW, 3, "web_fetch", "curve", "snapshot", 2)
        _log(self.store, "run", lambda: NOW + timedelta(seconds=1), 4, "WebFetch", "SOFR", "pending", 0)
        _log(self.store, "orphan", lambda: NOW, 1, "previous", "curve", "snapshot", 1)
        with self.store.connect() as db:
            activity = tool_activity(db, NOW, plan)
            self.assertEqual(activity.webWindow, "staggered")
            self.assertEqual(activity.model_dump()["steps"], [
                {"tool": "web_fetch", "outcome": "snapshot", "calls": 2, "observations": 6}])
            plan.released = 1
            self.assertEqual(tool_activity(db, NOW, plan).webWindow, "open")
            plan.weeklyFor, plan.flexibleLeft = "cftc", 1
            self.assertEqual(tool_activity(db, NOW, plan).webWindow, "reserved")
            self.assertEqual(count(db, NOW, "data"), 0)

    def test_native_priority_keeps_hard_reserves_and_honors_live_policy_disable(self):
        from backend.research_agent_web import window
        from backend.research_radar_feeds import RequestPlan
        plan = RequestPlan(flexibleLeft=2, released=0, nextRelease=None)
        with self.store.connect() as db:
            original = policy(db)
            self.assertEqual(original.webMode, "shared")
            self.assertEqual(window(db, NOW, plan), "staggered")
        changed = update_policy(self.store, original.model_copy(update={"webMode": "priority", "dailyRequests": 16}))
        with self.store.connect() as db:
            self.assertEqual(window(db, NOW, plan), "open")
            plan.flexibleLeft = 0
            self.assertEqual(window(db, NOW, plan), "exhausted")
            plan.weeklyFor, plan.flexibleLeft = "cftc", 1
            self.assertEqual(window(db, NOW, plan), "reserved")
        session = Investigation(self.store, acquire(self.store, NOW), lambda: NOW, PACKET, {}, native=True)
        update_policy(self.store, changed.model_copy(update={"webMode": "off"}))
        with self.store.connect() as db:
            self.assertEqual(window(db, NOW, plan), "disabled")
        self.assertFalse(session.exchange("PreToolUse", SOFR_LATEST)["allow"])
        with self.store.connect() as db:
            self.assertEqual(count(db, NOW, "data"), 0)

    def test_webfetch_hook_pins_question_and_ignores_duplicate_completion(self):
        import json
        import subprocess
        import sys
        from backend.research_agent_cli import _bridge, _native_fetch, SUPPORTED
        from backend.research_agent_web import SOFR
        if not SUPPORTED:
            self.skipTest("requires local sockets")
        with self.store.connect() as db:
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 16}))
        session = Investigation(self.store, acquire(self.store, NOW), lambda: NOW, PACKET, {}, native=True)

        def hook(event="PreToolUse", url=SOFR_LATEST):
            payload = dict(hook_event_name=event, tool_name="WebFetch",
                           tool_input={"url": url, "prompt": "untrusted question", "other": True})
            proc = subprocess.run([sys.executable, "-I", "-S", self.root / "verify.py"],
                                  input=json.dumps(payload), capture_output=True, text=True, check=True, timeout=5)
            return json.loads(proc.stdout).get("hookSpecificOutput")

        _native_fetch(self.root)
        with _bridge(self.root, session.exchange):
            self.assertEqual(hook(url=SOFR_LATEST + "?changed")["permissionDecision"], "deny")
            grant = hook()
            self.assertEqual(grant["permissionDecision"], "allow")
            self.assertEqual(grant["updatedInput"], {"url": SOFR_LATEST, "prompt": SOFR.question})
            hook("PostToolUseFailure")
            hook("PostToolUse")
            self.assertEqual(session.native_step.outcome, "unavailable")
            self.assertEqual(hook()["permissionDecision"], "deny")
        with self.store.connect() as db:
            self.assertEqual(count(db, NOW, "data"), 1)

    def test_native_webfetch_pin_and_atomic_charge(self):
        with self.store.connect() as db:
            settings = policy(db)
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 16}))
        token = acquire(self.store, NOW)
        session = Investigation(self.store, token, lambda: NOW, PACKET, {}, native=True)
        self.assertFalse(session.exchange("PreToolUse", SOFR_LATEST + "?anything")["allow"])
        self.assertTrue(session.exchange("PreToolUse", SOFR_LATEST)["allow"])
        self.assertFalse(session.exchange("PreToolUse", SOFR_LATEST)["allow"])
        session.exchange("PostToolUse", SOFR_LATEST)
        self.assertEqual(session.steps[0].outcome, "consulted")
        with self.store.connect() as db:
            self.assertEqual(count(db, NOW, "data"), 1)
            self.assertEqual(db.execute("SELECT sum(attempts) FROM public_request_usage").fetchone(), (1,))
