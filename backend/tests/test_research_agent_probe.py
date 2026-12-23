"""The opt-in model probe runs the real protocol on a disposable pair of synthetic prices."""

import asyncio
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.research_agent_archive import valid_finding
from backend.research_agent_probe import check_model
from backend.research_autonomy import service_id
from backend.research_model import LocalResearchModel
from backend.research_models import AgentProbeRequest
from backend.research_store import ResearchConflict, ResearchStore, _iso
from backend.tests.test_research_autonomy import Analyst, LOCAL, ROOT, call, final
from backend.tests.test_research_model import completion, model_server
from scripts.check_research_model import CASES, OPTIONS, arguments, check, exercise, passed, unmet_check
from scripts.preview_research import Demonstration, recalculate


class WorkflowProbeTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo",
                                                   "RICHMAN_AGENT_ADMIN_TOKEN": "test-only"}, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "source.db"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.app = create_app(research_store=self.store)
        self.engine = self.app.state.research
        self.engine.automatic = False
        self.engine.local_model = Demonstration()
        self.headers = LOCAL | {"X-Richman-Admin": "test-only"}

    def client(self):
        return TestClient(self.app, client=("127.0.0.1", 123), base_url="http://127.0.0.1:8000")

    def body(self, client):
        view = client.get(ROOT + "/tasks").raise_for_status().json()["automation"]
        return {key: view[key] for key in ("provider", "model", "policy")}

    def test_all_cases_must_be_selected_explicitly_and_are_not_silently_combined(self):
        base = ["--url", "http://127.0.0.1:8007/v1", "--model", "test"]
        self.assertIsNone(arguments(base).case)
        self.assertEqual(arguments(base + ["--all"]).case, OPTIONS)
        self.assertEqual(len(OPTIONS), len(set(OPTIONS)))
        cases = ["--case", "reversal", "--case", "unchanged"]
        self.assertEqual(arguments(base + cases).case, ["reversal", "unchanged"])
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            arguments(base + cases + ["--all"])

    def test_batch_acceptance_stops_on_rate_limit_and_never_inherits_live_secrets(self):
        log = StringIO()
        with (model_server((429, b"private-server-message")) as server,
              patch.dict("os.environ", {"OPENAI_API_KEY": "not-for-tests", "RICHMAN_LOCAL_MODEL_API_KEY": "live"}),
              redirect_stdout(log)):
            args = SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/v1", model="fixture", repeat=2, case=None)
            self.assertFalse(asyncio.run(check(args)))
            request, = server.requests
            self.assertIsNone(request[1])
            self.assertNotIn("max_tokens", request[2])
            self.assertNotIn("live", log.getvalue())
            self.assertNotIn("private-server-message", log.getvalue())
            result = json.loads(log.getvalue())
            self.assertEqual(result["failure"], "rate_limit")
            self.assertEqual(result["unmetCheck"], "service")
            self.assertEqual(result["phases"], ["analysis"])
            self.assertFalse(result["passed"])

    def test_isolated_acceptance_requires_case_specific_results_including_a_real_abstention(self):
        class Model(Demonstration):
            async def complete_json(self, system, payload):
                if "filingChangeRefs" in payload:
                    filing, changes = next(iter(payload["filingChangeRefs"].items()))
                    if not changes:
                        return json.dumps(call("filing_comparison"))
                    return json.dumps(final([payload["triggerRefs"][0], filing, *changes],
                                            review=bool(payload.get("draft"))))
                return await super().complete_json(system, payload)

        for case in CASES:
            with self.subTest(case=case):
                with self.store.connect() as db:
                    before = db.execute("SELECT count(*) FROM research_agent_task").fetchone()
                result = asyncio.run(exercise(Model(), case))
                self.assertTrue(passed(case, result), (result.status, result.limitations))
                self.assertTrue(all(row.source == "demo" for row in result.evidence))
                self.assertFalse(passed(case, result.model_copy(update={"modelCalls": []})))
                if case == "abstain":
                    self.assertIsNone(result.reading)
                    self.assertTrue(result.waitingForEvidence)
                    result.modelCalls[-1].outcome = "invalid"
                    self.assertFalse(passed(case, result))
                with self.store.connect() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM research_agent_task").fetchone(), before)

    def test_replay_acceptance_requires_a_pinned_first_task_and_verified_second_observation(self):
        for case in ("recovery", "follow_up", "queue"):
            with self.subTest(case=case):
                history = []
                result = asyncio.run(exercise(Demonstration(), case, history=history))
                self.assertEqual(len(history), 2)
                if case == "queue":
                    self.assertEqual([task.attempts for task in history], [1, 1])
                    self.assertTrue(all(task.modelCalls and not task.automaticRetries for task in history))
                self.assertFalse(passed(case, history[0]))
                self.assertTrue(passed(case, result), result.limitations)
                self.assertNotEqual(history[0].origin.reportId, result.origin.reportId)
                if case == "recovery":
                    self.assertTrue(history[0].waitingForEvidence)
                    self.assertEqual(result.origin.recovery.taskId, history[0].id)
                    self.assertEqual(result.steps[0].requestedBy, "system")
                    result.origin.recovery = None
                else:
                    self.assertEqual(history[0].status, "completed")
                    self.assertEqual(result.origin.previousTaskId, history[0].id)
                    self.assertTrue(result.origin.volumeSignal)
                    result.origin.previousTaskId = None
                self.assertFalse(passed(case, result))

    @staticmethod
    def reviewed_exchange(author, reviewer):
        tools = call("relative_window", sessions=20, benchmark="ARCX:SPY")
        tools["toolCalls"].append({"id": "risk", "name": "risk_window", "arguments": {"sessions": 20}})
        reading = final(["E1", "E2", "E3"])
        reading["reading"]["risks"][0]["evidenceIds"] = ["E9"]
        reviewed = final(["E1", "E2", "E3"], review=True)
        reviewed["reading"]["risks"][0]["evidenceIds"] = ["E9"]
        return [(200, json.dumps(json.loads(completion(json.dumps(reply))) | {"model": name}).encode())
                for reply, name in ((tools, author), (reading, author), (reviewed, reviewer))]

    def test_second_model_uses_only_the_configured_service_and_replay_requires_both_receipts(self):
        with model_server(*self.reviewed_exchange("vendor/original-1", "vendor/check-2")) as server:
            url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
            model = LocalResearchModel(url, "draft", api_key="service-secret", review_name="check")
            self.assertEqual(service_id(model), service_id(LocalResearchModel(url, "draft")))
            self.assertEqual(service_id(model, reviewer=True), service_id(LocalResearchModel(url, "check")))
            self.assertNotEqual(service_id(model, reviewer=True), service_id(model))
            task = asyncio.run(exercise(model, "benchmark"))
            self.assertTrue(passed("benchmark", task), task.limitations)
            self.assertEqual(task.reviewModel, "check")
            self.assertEqual([row.requestedModel for row in task.modelCalls], ["draft", "draft", "check"])
            self.assertEqual([body["model"] for _, _, body in server.requests], ["draft", "draft", "check"])
            for route, auth, body in server.requests:
                self.assertEqual(route, "/v1/chat/completions")
                self.assertEqual(auth, "Bearer service-secret")
                self.assertNotIn("max_tokens", body)
            self.assertNotIn("service-secret", task.model_dump_json())
            self.assertTrue(valid_finding(task))
            for change in (
                lambda t: t.modelCalls.pop(),
                lambda t: setattr(t.modelCalls[-1], "reportedModel", "Vendor/Original-1"),
                lambda t: setattr(t.modelCalls[-1], "requestedModel", "different"),
                lambda t: setattr(t.modelCalls[-2], "attempt", 99),
                lambda t: setattr(t.modelCalls[-2], "reportedModel", None),
                lambda t: setattr(t, "reviewModel", None),
            ):
                altered = task.model_copy(deep=True)
                change(altered)
                self.assertFalse(valid_finding(altered))

    def test_distinct_reviewer_missing_or_identical_response_names_block_publication(self):
        for author, reviewer in (("one", "One"), ("one", "unknown"), (None, "two"), ("one", "gateway secret")):
            with self.subTest(author=author, reviewer=reviewer), model_server(
                *self.reviewed_exchange(author, reviewer)
            ) as server:
                model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                           "writer", review_name="reviewer")
                outcome = asyncio.run(exercise(model, "benchmark"))
                self.assertEqual(outcome.status, "needs_review")
                self.assertEqual(len(server.requests), 3 if author else 2)
                self.assertIsNone(outcome.reading)
                self.assertIn("模型名", outcome.reviews[-1].detail)
                self.assertFalse(passed("benchmark", outcome))

    def test_review_route_is_pinned_at_probe_submission(self):
        with model_server(*self.reviewed_exchange("writer-001", "reviewer-002")) as server:
            self.engine.local_model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                                        "writer", review_name="reviewer")
            with self.client() as client:
                edit = self.body(client)
                endpoint = ROOT + "/probe"
                for stale in (edit, edit | {"reviewModel": "previous"}):
                    self.assertEqual(client.post(endpoint, headers=self.headers, json=stale).status_code, 409)
                self.assertFalse(server.requests)
                result = client.post(endpoint, headers=self.headers, json=edit | {"reviewModel": "reviewer"})
                self.assertTrue(result.raise_for_status().json()["verified"])
                self.assertEqual(result.json()["calls"][-1]["requestedModel"], "reviewer")

    def test_emits_only_synthetic_input_and_receipts_with_the_scheduler_off(self):
        tools = call("relative_window", sessions=20, benchmark="ARCX:SPY")
        tools["toolCalls"].append({"id": "risk", "name": "risk_window", "arguments": {"sessions": 20}})
        reading = final(["E1", "E2", "E3"])
        reading["reading"]["risks"][0]["evidenceIds"] = ["E9"]
        reviewed = final(["E1", "E2", "E3"], review=True)
        reviewed["reading"]["risks"][0]["evidenceIds"] = ["E9"]
        responses = [(200, completion(json.dumps(reply))) for reply in (tools, reading, reviewed)]
        # No live sources are used, even when the enclosing app is in live mode.
        with model_server(*responses) as server:
            self.engine.local_model = LocalResearchModel(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "fixture", api_key="private-probe-key",
            )
            with self.client() as client, patch("backend.research_orchestrator.demo_data_enabled", return_value=False):
                body = self.body(client)
                endpoint = ROOT + "/probe"
                denied = client.post(endpoint, headers=LOCAL, json=body)
                self.assertEqual(denied.json()["detail"], "agent_admin_required")
                untrusted = client.post(endpoint, headers=self.headers | {"Origin": "https://example.org"}, json=body)
                self.assertEqual(untrusted.status_code, 403)
                self.assertEqual(client.post(endpoint, headers=self.headers,
                                             json=body | {"model": "other"}).status_code, 409)
                self.assertEqual(client.post(endpoint, headers=self.headers,
                                             json=body | {"question": "private"}).status_code, 422)
                self.assertFalse(server.requests)
                result = client.post(endpoint, headers=self.headers, json=body).raise_for_status().json()
                self.assertTrue(result["verified"], result)
                self.assertEqual(result["toolCalls"], 2)
                self.assertEqual([row["phase"] for row in result["calls"]], ["analysis", "analysis", "challenge"])
                self.assertNotIn("private-probe-key", json.dumps(result))
                self.assertNotIn("reading", result)
                self.assertEqual(len(server.requests), 3)
                for _, _, request in server.requests:
                    self.assertNotIn("max_tokens", request)
                    payload = json.loads(request["messages"][-1]["content"])
                    self.assertEqual(payload["topic"], "XNAS:MU")
                    self.assertEqual(payload["benchmarks"], ["ARCX:SPY"])
                    self.assertTrue(all(row["source"] == "demo" for row in payload["evidence"]))
                    if payload["stage"] == "investigate":
                        self.assertEqual(payload["nextAction"], "tools")
                        self.assertNotIn("finalTemplate", payload)
                        self.assertNotIn("computedReadings", payload)
                    elif payload["stage"] == "challenge":
                        self.assertNotIn("computedReadings", payload)
                        self.assertNotIn("finalTemplate", payload)
                        self.assertNotIn("detail", payload["crossChecks"][0])
                        self.assertEqual(set(payload["measurements"]), {"E2", "E3", "E9"})
                        self.assertLess(payload["measurements"]["E2"]["value"], 0)
                        self.assertEqual(payload["measurements"]["E3"]["referenceValue"], 0)
                        self.assertTrue(all(value == "<比较结果>" for value in
                                            payload["auditTemplate"]["audit"]["directions"].values()))
                    else:
                        notes = payload["computedReadings"]
                        self.assertIn("跑输", notes["E2"])
                        self.assertIn("上涨", notes["E3"])
                        self.assertIn("回撤", notes["E9"])
                        self.assertNotIn("E1", notes)
                        self.assertIn("evidenceIds", payload["finalTemplate"]["reading"]["risks"][0])
                        basis = payload["finalTemplate"]["reading"]["summary"][0]["evidenceIds"]
                        self.assertEqual(set(basis), {"E1", "E2", "E3"})
                self.assertFalse(self.store.agent_tasks())
                self.assertIsNone(self.store.latest())
                self.assertFalse(self.engine.automatic)

    def test_contradictory_or_placeholder_language_cannot_pass_even_with_exact_references(self):
        class Faulty(Demonstration):
            def __init__(self, headline):
                self.headline = headline

            async def complete_json(self, system, payload):
                answer = json.loads(await super().complete_json(system, payload))
                if "reading" in answer:
                    answer["reading"]["headline"] = self.headline
                return json.dumps(answer)

        for headline, expected in (("MU 跑赢 SPY", "收益差方向"), ("<对象和定性判断>", "占位符")):
            with self.subTest(headline=headline):
                result = asyncio.run(check_model(Faulty(headline)))
                self.assertFalse(result.verified)
                self.assertFalse(result.challengePassed)
                self.assertIn(expected, result.detail)

    def test_independent_review_rejects_wrong_missing_extra_and_unsubstantiated_comparisons(self):
        class Incorrect(Demonstration):
            def __init__(self, fault):
                self.fault = fault

            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if audit := reply.get("audit"):
                    directions = audit["directions"]
                    first = next(iter(directions))
                    if self.fault == "reverse":
                        directions[first] = "higher" if directions[first] == "lower" else "lower"
                    elif self.fault == "missing":
                        del directions[first]
                    elif self.fault == "extra":
                        directions["E999"] = "unchanged"
                    elif self.fault == "mixed":
                        reply["reading"] = payload["draft"]["reading"]
                    elif self.fault == "fabricated":
                        audit["counterexample"]["evidenceIds"] = ["E99"]
                    elif self.fault == "copy":
                        audit["counterexample"]["text"] = payload["draft"]["reading"]["risks"][0]["text"]
                    elif self.fault == "reverse_counter":
                        audit["counterexample"] = {"text": "MU 跑赢 SPY。", "evidenceIds": [first]}
                    elif self.fault == "number":
                        audit["counterexample"]["text"] = "回撤达 95%"
                return json.dumps(reply)

        for fault in ("reverse", "missing", "extra", "mixed", "fabricated", "copy", "reverse_counter", "number"):
            with self.subTest(fault=fault):
                result = asyncio.run(exercise(Incorrect(fault), "benchmark"))
                self.assertEqual(result.status, "needs_review")
                self.assertIsNone(result.reading)
                self.assertFalse(passed("benchmark", result))
                self.assertEqual(result.modelCalls[-1].phase, "challenge")
                if fault in ("reverse", "missing", "extra"):
                    self.assertEqual(unmet_check("benchmark", result, False), "direction_check")
                self.assertFalse(any(item.directionChecks for item in result.reviews))

    def test_echoed_abstention_prompts_for_a_reason_and_specific_dissent_stops_immediately(self):
        class Dissenter(Demonstration):
            def __init__(self, responses):
                self.responses = iter(responses)
                self.reviews = []

            async def complete_json(self, system, payload):
                if payload.get("draft"):
                    self.reviews.append(payload)
                    return json.dumps({"action": "insufficient", "limitations": [next(self.responses)]})
                return await super().complete_json(system, payload)

        genuine = "缺少可供核查的同期复权记录。"
        for echoed in ("具体缺口", "缺少的具体资料。", "<具体的证据缺口>", None):
            provider = Dissenter([echoed, genuine] if echoed else [genuine])
            task = asyncio.run(exercise(provider, "benchmark"))
            with self.subTest(echoed=echoed):
                self.assertEqual(task.status, "needs_review")
                self.assertIsNone(task.reading)
                self.assertIn(genuine, task.limitations)
                self.assertEqual(task.modelCalls[-1].outcome, "insufficient")
                self.assertEqual(unmet_check("benchmark", task, False), "evidence_gap")
                self.assertEqual(len(provider.reviews), 2 if echoed else 1)
                if echoed:
                    self.assertNotIn(echoed, task.limitations)
                    self.assertEqual(task.modelCalls[-2].outcome, "invalid")
                    self.assertIn("占位符", provider.reviews[-1]["correction"])
                    self.assertNotIn("comparisonPairs", provider.reviews[-1])
                    self.assertIn("value 大于 referenceValue", provider.reviews[-1]["auditInstructions"])
                    self.assertIn("reviewLimits", provider.reviews[-1])

    def test_repeated_template_is_a_failed_check_and_never_published(self):
        class Echo(Demonstration):
            async def complete_json(self, system, payload):
                if payload.get("draft"):
                    return json.dumps({"action": "insufficient", "limitations": ["具体缺口"]})
                return await super().complete_json(system, payload)

        task = asyncio.run(exercise(Echo(), "benchmark"))
        self.assertIsNone(task.reading)
        self.assertFalse(passed("benchmark", task))
        self.assertEqual(unmet_check("benchmark", task, False), "placeholder")
        self.assertEqual(sum(c.phase == "challenge" for c in task.modelCalls), 3)

    def test_earlier_echo_is_not_reintroduced_by_an_unrelated_schema_repair(self):
        class MixedRepairs(Demonstration):
            def __init__(self):
                self.requests = []

            async def complete_json(self, system, payload):
                if payload.get("draft"):
                    self.requests.append((system, payload))
                    if len(self.requests) == 1:
                        return json.dumps({"action": "insufficient", "limitations": ["具体缺口"]})
                    if len(self.requests) == 2:
                        return json.dumps({"action": "final", "audit": {}})
                return await super().complete_json(system, payload)

        model = MixedRepairs()
        task = asyncio.run(exercise(model, "benchmark"))
        self.assertTrue(passed("benchmark", task), task.limitations)
        self.assertEqual(len(model.requests), 3)
        for system, payload in model.requests[1:]:
            self.assertIn("insufficient", system)
            self.assertNotIn('["具体缺口"]', system)
            self.assertEqual(payload["measurements"], model.requests[0][1]["measurements"])
            self.assertIn("带符号", payload["auditInstructions"])
            self.assertEqual(set(payload["auditTemplate"]["audit"]["directions"].values()),
                             {"<higher 或 lower 或 unchanged>"})

    def test_review_repairs_keep_both_causal_and_numeric_limits_without_echoing_rejected_text(self):
        class Reviewer(Demonstration):
            def __init__(self):
                self.reviews = []

            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if audit := reply.get("audit"):
                    self.reviews.append(payload)
                    point = audit["counterexample"]
                    if len(self.reviews) == 1:
                        point["text"] = "未核实订单推动股价上涨。"
                    elif len(self.reviews) == 2:
                        point["text"] = "未核实订单占比达百分之五。"
                return json.dumps(reply)

        provider = Reviewer()
        result = asyncio.run(exercise(provider, "benchmark"))
        self.assertTrue(passed("benchmark", result), result.limitations)
        draft, causal, numeric = provider.reviews
        self.assertIn("reading.risks", causal["correction"])
        self.assertIn(causal["correction"], numeric["earlierCorrections"])
        self.assertIn("数值口径", numeric["correction"])
        for repair in (causal, numeric):
            self.assertEqual(repair["measurements"], draft["measurements"])
            self.assertIn("因果措辞", repair["auditInstructions"])
            self.assertIn("金额", repair["auditInstructions"])
            self.assertNotIn("未核实订单", json.dumps(repair, ensure_ascii=False))
        self.assertNotIn("未核实订单", result.model_dump_json())

    def test_review_repair_shows_the_operands_without_supplying_a_direction(self):
        class Repair(Demonstration):
            def __init__(self):
                self.audits = []

            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if audit := reply.get("audit"):
                    self.audits.append(payload)
                    if not payload.get("correction"):
                        first = next(iter(audit["directions"]))
                        audit["directions"][first] = "higher" if audit["directions"][first] != "higher" else "lower"
                return json.dumps(reply)

        for case in ("unchanged", "prediction", "funding", "benchmark", "volume", "reversal", "revision"):
            with self.subTest(case=case):
                model = Repair()
                result = asyncio.run(exercise(model, case))
                self.assertTrue(passed(case, result), result.limitations)
                first, again = model.audits[-2:]
                self.assertNotIn("comparisonPairs", first)
                self.assertEqual(first["measurements"], again["measurements"])
                self.assertNotIn("computedReadings", again)
                if case in ("unchanged", "prediction", "funding"):
                    expected = {"unchanged": [47, 47], "prediction": [51, 46], "funding": [-0.012, 0.018]}
                    self.assertEqual(again["comparisonPairs"], {again["quoteRef"]: expected[case]})
                    self.assertEqual(again["auditTemplate"]["audit"]["directions"],
                                     {again["quoteRef"]: "<higher 或 lower 或 unchanged>"})
                else:
                    self.assertNotIn("comparisonPairs", again)
                    self.assertIn("value 大于 referenceValue", again["auditInstructions"])
                    if case in ("volume", "reversal"):
                        self.assertEqual(again["measurements"][again["volumeRef"]]["referenceValue"], 1)

    def test_audited_record_requires_bound_comparisons_and_the_added_counterexample(self):
        result = asyncio.run(exercise(Demonstration(), "volume"))
        self.assertTrue(passed("volume", result), result.limitations)
        checked = result.reviews[-1].directionChecks[0]
        self.assertGreaterEqual(len(result.reviews[-1].directionChecks), 2)
        self.assertEqual((checked.referenceValue, checked.direction), (1, "higher"))
        self.assertIn(checked.evidenceId, result.reading.risks[-1].evidenceIds)
        self.assertTrue(valid_finding(result))
        for field, value in (("referenceValue", 0), ("direction", "lower"), ("evidenceId", "wrong")):
            forged = result.model_copy(deep=True)
            setattr(forged.reviews[-1].directionChecks[0], field, value)
            self.assertFalse(valid_finding(forged))
        result.reading.risks.pop()
        self.assertFalse(valid_finding(result))

    def test_replay_rejects_unbound_steps_missing_receipts_and_evidence_past_cutoff(self):
        task = asyncio.run(exercise(Demonstration(), "benchmark"))
        self.assertTrue(passed("benchmark", task), task.limitations)
        self.assertTrue(valid_finding(task))
        for mutation in (
            lambda t: t.steps.clear(),
            lambda t: setattr(t, "toolCalls", 0),
            lambda t: setattr(t.steps[0], "round", 2),
            lambda t: setattr(t.steps[0], "tool", "other"),
            lambda t: t.steps[0].arguments.update(sessions=5),
            lambda t: t.steps[0].arguments.update(benchmark="XNAS:QQQ"),
            lambda t: t.steps[0].output.update(start="2010-01-01"),
            lambda t: t.steps[0].evidenceIds.pop(),
            lambda t: t.steps[1].evidenceIds.reverse(),
            lambda t: t.steps[1].output.update(end="2036-01-01"),
            lambda t: t.modelCalls.pop(0),
            lambda t: setattr(t.modelCalls[-1], "phase", "analysis"),
            lambda t: setattr(t.modelCalls[0], "outcome", "final"),
            lambda t: setattr(t.reviews[-1], "round", 1),
            lambda t: setattr(t.evidence[0], "observedAt", t.origin.asOf + timedelta(seconds=1)),
            lambda t: setattr(t.evidence[-1], "publishedAt", t.origin.asOf + timedelta(hours=1)),
        ):
            forged = task.model_copy(deep=True)
            mutation(forged)
            self.assertFalse(valid_finding(forged))

    def test_offline_check_recomputes_archived_values_and_compounds_both_daily_series(self):
        task = asyncio.run(exercise(Demonstration(), "benchmark"))
        wire = task.model_dump(mode="json")["evidence"]
        self.assertEqual(recalculate(wire), (6, 20))
        for fault in ("date", "leftReturn", "rightReturn", "unit", "volatility", "formula"):
            with self.subTest(fault=fault):
                data = task.model_dump(mode="json")["evidence"]
                spread = next(row for row in data if (row["calculation"] or {}).get("window"))
                pairs = spread["calculation"]["window"]["pairedReturns"]
                if fault == "date":
                    pairs[4]["sessionDate"] = pairs[3]["sessionDate"]
                elif fault in ("leftReturn", "rightReturn"):
                    pairs[3][fault] += .0001
                elif fault == "unit":
                    spread["unit"] = "%"
                elif fault == "volatility":
                    volatility = next(row for row in data if row["title"].endswith("日收益波动率"))
                    volatility["value"] *= 16
                else:
                    spread["calculation"]["formula"] = "未知公式"
                with self.assertRaises(ValueError):
                    recalculate(data)

    def test_replay_checks_each_session_source_and_label_even_if_endpoint_math_still_works(self):
        from backend.research_agent_calculations import relative_spread, valid_calculations

        task = asyncio.run(exercise(Demonstration(), "benchmark"))
        self.assertTrue(passed("benchmark", task), task.limitations)
        rows = {row.id: row for row in task.evidence}
        step = next(item for item in task.steps if item.tool == "relative_window")
        spread, own, start, end, peer, *_ = [rows[ref] for ref in step.evidenceIds]
        for item, field, value in (
            (own, "title", peer.title), (start, "title", end.title), (end, "observedAt", None),
            (spread, "title", "与另一对象的收益差"), (spread, "source", "unrelated"),
            (peer, "observedAt", None), (spread, "detail", "以下是超额年化收益率"),
        ):
            with self.subTest(row=item.title, field=field):
                updated = item.model_copy(update={field: value})
                self.assertFalse(valid_calculations(task, {**rows, item.id: updated}))

        # Preserve both cumulative products, endpoints and the host ID while
        # moving one intermediate return onto an already counted trading day.
        window = spread.calculation.window.model_copy(deep=True)
        window.pairedReturns[3].sessionDate = window.pairedReturns[2].sessionDate
        changed = relative_spread(own, peer, window.startDate, window.pairedReturns)
        del rows[spread.id]
        self.assertFalse(valid_calculations(task, {**rows, changed.id: changed}))

    def test_same_vintage_macro_replay_checks_dates_values_and_order_including_middle_points(self):
        class Macro(Demonstration):
            async def complete_json(self, system, payload):
                if payload.get("measurements"):
                    return await super().complete_json(system, payload)
                if not payload["toolResults"]:
                    return json.dumps(call("macro_window", observations=3))
                delta = payload["toolResults"][0]["evidenceRefs"][0]
                response = final([payload["triggerRefs"][0], delta], watch="macro")
                reading = response["reading"]
                reading["headline"] = "失业率低于同版窗口的起点"
                reading["summary"][0]["text"] = "本次读数低于同一查询版本的起始观测。"
                reading["risks"][0]["text"] = "早期读数可能经过修订。"
                reading["nextChecks"][0]["text"] = "下次发布后核对相同观察间隔的变化方向。"
                return json.dumps(response)

        task = asyncio.run(exercise(Macro(), "macro"))
        self.assertTrue(passed("macro", task), (task.limitations, task.retryBlocked))
        wire = task.model_dump(mode="json")["evidence"]
        self.assertEqual(recalculate(wire), (1, 0))
        next(item for item in wire if item.get("calculation"))["value"] += 0.01
        with self.assertRaises(ValueError):
            recalculate(wire)
        self.assertEqual(task.reviews[-1].directionChecks[0].direction, "lower")
        for edit in (
            lambda t: t.steps.clear(),
            lambda t: t.steps[0].evidenceIds.pop(2),
            lambda t: t.steps[0].output["vintageDates"].__setitem__(1, "2030-01-01"),
            lambda t: t.steps[0].arguments.update(observations=1),
            lambda t: setattr(t.evidence[-2], "value", 9.1),
            lambda t: setattr(t.evidence[-2], "title", "其他指标"),
            lambda t: setattr(t.evidence[-2], "detail", "统计期与发布日相同"),
        ):
            altered = task.model_copy(deep=True)
            edit(altered)
            self.assertFalse(valid_finding(altered))

    def test_successful_generic_answer_does_not_replace_exact_tool_and_citation_checks(self):
        result = asyncio.run(check_model(Analyst()))
        self.assertTrue(result.challengePassed)
        self.assertFalse(result.verified)
        self.assertFalse(result.benchmarkCited)
        self.assertFalse(result.drawdownCited)

    def test_benchmark_in_the_summary_alone_does_not_establish_absolute_performance(self):
        class IncompleteSummary(Demonstration):
            async def complete_json(self, system, payload):
                raw = await super().complete_json(system, payload)
                answer = json.loads(raw)
                if "reading" in answer:
                    own = payload["toolResults"][0]["evidenceRefs"][1]
                    answer["reading"]["summary"][0]["evidenceIds"].remove(own)
                    answer["reading"]["risks"][0]["evidenceIds"].append(own)
                return json.dumps(answer)

        result = asyncio.run(check_model(IncompleteSummary()))
        self.assertTrue(result.challengePassed)
        self.assertTrue(result.drawdownCited)
        self.assertFalse(result.benchmarkCited)
        self.assertFalse(result.verified)

    def test_failure_and_cooldown_do_not_expose_provider_response(self):
        with model_server((401, b"private-failure")) as server, self.client() as client:
            model = self.engine.local_model = LocalResearchModel(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "fixture")
            body = self.body(client)
            result = client.post(ROOT + "/probe", headers=self.headers, json=body).raise_for_status()
            self.assertFalse(result.json()["verified"])
            self.assertEqual(result.json()["calls"][0]["httpStatus"], 401)
            self.assertNotIn("private-failure", result.text)
            with self.store.connect() as db:
                db.execute("INSERT INTO research_agent_backoff VALUES(?,?,?)",
                           (service_id(model), _iso(datetime.now(UTC) + timedelta(hours=1)), "credentials"))
            denied = client.post(ROOT + "/probe", headers=self.headers, json=body)
            self.assertEqual(denied.json()["detail"], "agent_probe_cooldown")
            self.assertEqual(len(server.requests), 1)

    def test_unapproved_acp_cannot_be_started_by_the_probe(self):
        self.engine.acp_agent_model, self.engine.local_model = Analyst(), None
        with self.client() as client:
            body = self.body(client)
            response = client.post(ROOT + "/probe", headers=self.headers, json=body)
            self.assertEqual(response.status_code, 409)
            self.assertFalse(self.engine.acp_agent_model.requests)

    def test_duplicate_rejected_and_cancelled_probe_releases_its_slot(self):
        async def exercise():
            manager = self.app.state.agent_tasks
            state = await manager.automation()
            edit = AgentProbeRequest(policy=state.policy, model=state.model, provider=state.provider)
            started = asyncio.Event()

            async def hang(*args):
                started.set()
                await asyncio.Event().wait()

            with patch("backend.research_agent_probe.check_model", side_effect=hang):
                pending = asyncio.create_task(manager.probe(edit))
                await asyncio.wait_for(started.wait(), 2)
                with self.assertRaisesRegex(ResearchConflict, "agent_probe_busy"):
                    await manager.probe(edit)
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            self.assertTrue((await manager.probe(edit)).verified)
            self.assertFalse(self.store.agent_tasks())

        asyncio.run(exercise())
