"""A typed quantitative correction is a new, separately audited submission."""

import asyncio
from copy import deepcopy
import json
from unittest import TestCase

from backend.research_agent_archive import valid_finding
from scripts.check_research_model import exercise, passed
from scripts.preview_research import Demonstration


class SelectingAnalyst(Demonstration):
    def __init__(self, mutate=None):
        self.requests = []
        self.mutate = mutate

    async def complete_json(self, system, payload):
        self.requests.append(deepcopy(payload))
        if payload["stage"] == "investigate" or payload["stage"] == "challenge":
            if "filingChangeRefs" in payload and not payload.get("draft"):
                return json.dumps({"action": "tools", "toolCalls": [
                    {"id": "compare", "name": "filing_comparison", "arguments": {}},
                ]})
            return await super().complete_json(system, payload)
        if "planTemplate" not in payload:
            return json.dumps({"action": "final", "reading": {"summary": ["Rejected original statement"]}})
        # Predetermined readings of the offline fixture. Supply every actual
        # reference explicitly instead of accepting any suggested direction.
        if "filingChangeRefs" in payload:
            findings, risk = {"E3": "higher", "E4": "lower"}, ("E4", "lower", "restatement")
        elif "volumeRef" in payload:
            ref = payload["volumeRef"]
            findings, risk = {ref: "higher"}, (ref, "higher", "participants")
        else:
            findings, risk = {"E3": "higher", "E2": "lower"}, ("E9", "lower", "intraday")
        reply = {"action": "final", "plan": {
            "basis": "E1", "verdict": "initial", "observations": findings,
            "risk": {"ref": risk[0], "direction": risk[1], "limit": risk[2]},
            "follow": {"ref": next(iter(findings)), "test": "change"},
        }}
        if "observedDifference" in payload:
            reply["plan"].update(verdict="challenged", verification={
                "anchor": "E2", "observed": "E1", "delta": "E3", "direction": "lower",
            })
        if self.mutate:
            self.mutate(reply)
        return json.dumps(reply)


class QuantitativeRepairTest(TestCase):
    def test_observed_direction_must_not_copy_the_previous_hypothesis_or_override_host_result(self):
        analyst = SelectingAnalyst()
        history = []
        task = asyncio.run(exercise(analyst, "reversal", history=history))
        self.assertEqual(len(history), 1)
        self.assertTrue(passed("reversal", task), task.limitations)
        self.assertTrue(valid_finding(task))
        self.assertEqual(task.comparison.result, "missed")
        self.assertEqual(task.tracking.verdict, "challenged")
        self.assertIn("方向条件未满足", task.reading.summary[0].text)
        self.assertEqual(task.reading.summary[0].evidenceIds, [
            task.comparison.condition.evidenceId, task.comparison.observedId, task.comparison.deltaId,
        ])
        self.assertEqual(analyst.requests[-2]["previous"]["comparison"]["direction"], "higher")
        actual = analyst.requests[-2]["observedDifference"]
        self.assertEqual((actual["anchor"]["ref"], actual["observed"]["ref"]), ("E2", "E1"))
        self.assertLess(actual["observed"]["value"], actual["anchor"]["value"])
        self.assertEqual(actual["observed"]["value"] - actual["anchor"]["value"], actual["value"])
        self.assertLess(analyst.requests[-1]["measurements"]["E3"]["value"], 0)
        self.assertEqual([item.direction for item in task.reviews[-1].directionChecks], ["lower", "higher"])
        for mutation in (
            lambda row: row["plan"].pop("verification"),
            lambda row: row["plan"]["verification"].update(observed="E2", anchor="E1"),
            lambda row: row["plan"]["verification"].update(direction="higher"),
            lambda row: row["plan"]["verification"].update(delta="E4"),
            lambda row: row["plan"].update(verdict="supported"),
        ):
            rejected = asyncio.run(exercise(SelectingAnalyst(mutation), "reversal"))
            self.assertEqual(rejected.status, "needs_review")
            self.assertIsNone(rejected.reading)
        for statement in ("上次登记的方向条件已满足", "原方向条件成立", "此前设定的收盘条件兑现"):
            tampered = task.model_copy(deep=True)
            tampered.reading.headline = statement
            self.assertFalse(valid_finding(tampered))

    def test_declares_plan_only_in_repair_and_expands_real_sources_for_review(self):
        for case, expected, limit in (
            ("volume", "高于此前 20 期均量", "交易方身份"),
            ("filing", "营业利润低于上年同期", "重述"),
            ("benchmark", "跑输 SPY", "盘中低点"),
        ):
            with self.subTest(case=case):
                provider = SelectingAnalyst()
                result = asyncio.run(exercise(provider, case))
                self.assertTrue(passed(case, result), result.limitations)
                self.assertTrue(valid_finding(result))
                draft, rewrite, challenge = provider.requests[-3:]
                self.assertNotIn("planTemplate", draft)
                self.assertIn("planTemplate", rewrite)
                self.assertNotIn("finalTemplate", rewrite)
                self.assertNotIn("planTemplate", challenge)
                self.assertNotIn("plan", challenge["draft"])
                self.assertNotIn("computedReadings", challenge)
                self.assertEqual(draft["evidence"], challenge["evidence"])
                self.assertEqual(draft["toolResults"], challenge["toolResults"])
                self.assertIn("定量初稿", result.reviews[-2].detail)
                self.assertTrue(result.reviews[-1].directionChecks)
                self.assertEqual(result.modelCalls[-1].phase, "challenge")
                self.assertIn(expected, result.reading.headline)
                self.assertIn(limit, result.reading.risks[0].text)
                self.assertIn("不再成立", result.reading.nextChecks[0].text)
                self.assertNotIn("Rejected original", result.model_dump_json())
                self.assertNotIn("Rejected original", json.dumps(provider.requests))

    def test_method_selection_is_checked_against_the_measurement_and_the_actual_draft(self):
        class MethodReviewer(SelectingAnalyst):
            def __init__(self, ref, code):
                super().__init__()
                self.choice = {"ref": ref, "limit": code}

            async def complete_json(self, system, payload):
                reply = json.loads(await super().complete_json(system, payload))
                if "audit" in reply:
                    reply["audit"]["counterexample"] = self.choice
                return json.dumps(reply)

        provider = MethodReviewer("E2", "single_day")
        result = asyncio.run(exercise(provider, "volume"))
        self.assertTrue(passed("volume", result), result.limitations)
        challenge = provider.requests[-1]
        options = challenge["reviewLimits"]
        self.assertEqual(set(options), {"E2"})
        self.assertNotIn("participants", options["E2"])
        self.assertNotIn("intraday", options["E2"])
        self.assertEqual(result.reading.risks[-1].text, options["E2"]["single_day"])
        self.assertEqual(result.reading.risks[-1].evidenceIds, [result.evidence[1].id])
        self.assertIn("方法局限", result.reviews[-1].detail)
        self.assertTrue(valid_finding(result))
        for ref, code in (("E2", "participants"), ("E2", "intraday"), ("E99", "single_day"),
                          ("E1", "turnover"), ("E2", "unrecognized-sensitive-key")):
            with self.subTest(ref=ref, code=code):
                bad = MethodReviewer(ref, code)
                result = asyncio.run(exercise(bad, "volume"))
                self.assertEqual(result.status, "needs_review")
                self.assertIsNone(result.reading)
                self.assertIn("reviewLimits", result.reviews[-1].detail)
                self.assertNotIn("unrecognized-sensitive-key", result.model_dump_json())
                self.assertNotIn("unrecognized-sensitive-key", json.dumps(bad.requests))
                self.assertEqual(bad.requests[-1]["auditMode"], "review_only")
                self.assertFalse(bad.requests[-1]["tools"])
                self.assertEqual(bad.requests[-1]["maxToolsThisRound"], 0)

    def test_unverifiable_choice_never_causes_implicit_correction_or_approval(self):
        for case, mutate, expected in (
            ("volume", lambda p: p["plan"]["observations"].update(E2="lower"), "方向"),
            ("volume", lambda p: p["plan"]["risk"].update(direction="lower"), "方向"),
            ("volume", lambda p: p["plan"]["risk"].update(limit="intraday"), "局限代码"),
            ("volume", lambda p: p["plan"].update(basis="E3"), "触发"),
            ("volume", lambda p: p.update(tracking={"watch": "price", "verdict": "initial"}), "单独"),
            ("volume", lambda p: p["plan"].update(verdict="inconclusive"), "首次"),
            ("volume", lambda p: p["plan"]["follow"].update(ref="E1"), "follow"),
            ("volume", lambda p: p["plan"].update(untrusted="not-for-transmission"), "planTemplate"),
            ("benchmark", lambda p: p["plan"]["observations"].update(E6="higher"), "方向"),
            ("benchmark", lambda p: p["plan"]["risk"].update(ref="E99"), "方向"),
            ("benchmark", lambda p: p["plan"]["observations"].pop("E2"), "方向分歧"),
            ("filing", lambda p: p["plan"]["observations"].pop("E4"), "方向分歧"),
        ):
            with self.subTest(case=case, expected=expected):
                provider = SelectingAnalyst(mutate)
                result = asyncio.run(exercise(provider, case))
                self.assertEqual(result.status, "needs_review")
                self.assertIsNone(result.reading)
                self.assertIn(expected, result.reviews[-1].detail)
                self.assertNotIn("not-for-transmission", result.model_dump_json())
                self.assertNotIn("not-for-transmission", json.dumps(provider.requests))
                self.assertTrue(all(call.phase == "analysis" for call in result.modelCalls))

    def test_statement_repair_focuses_on_filing_without_hiding_prices_from_reviewer(self):
        class MultiToolAnalyst(SelectingAnalyst):
            async def complete_json(self, system, payload):
                if payload["stage"] == "investigate":
                    return json.dumps({"action": "tools", "toolCalls": [
                        {"id": "compare", "name": "filing_comparison", "arguments": {}},
                        {"id": "risk", "name": "risk_window", "arguments": {"sessions": 20}},
                    ]})
                return await super().complete_json(system, payload)

        model = MultiToolAnalyst()
        result = asyncio.run(exercise(model, "filing"))
        self.assertTrue(passed("filing", result), result.limitations)
        original, repair, audit = model.requests[-3:]
        self.assertIn("E9", original["computedReadings"])
        self.assertEqual(set(repair["computedReadings"]), {"E3", "E4"})
        self.assertEqual(set(repair["riskChoices"]), {"E3", "E4"})
        self.assertIn(repair["planTemplate"]["plan"]["risk"]["ref"], ("E3", "E4"))
        self.assertEqual(audit["evidence"], original["evidence"])
        self.assertEqual(audit["toolResults"], original["toolResults"])

        model = MultiToolAnalyst(lambda x: x["plan"]["risk"].update(ref="E9", limit="intraday"))
        self.assertEqual(asyncio.run(exercise(model, "filing")).status, "needs_review")

    def test_signed_change_repair_has_no_supplied_answer_and_audit_can_still_abstain(self):
        class Auditor(SelectingAnalyst):
            async def complete_json(self, system, payload):
                if payload["stage"] == "investigate":
                    return json.dumps({"action": "tools", "toolCalls": [
                        {"id": "r", "name": "relative_window", "arguments": {"sessions": 20, "benchmark": "ARCX:SPY"}},
                        {"id": "d", "name": "risk_window", "arguments": {"sessions": 20, "comparison": "previous"}},
                    ]})
                if payload["stage"] == "challenge":
                    self.requests.append(deepcopy(payload))
                    reason = "缺少独立的核对来源。" if payload.get("correction") else "single_source"
                    return json.dumps({"action": "insufficient", "limitations": [reason]})
                return await super().complete_json(system, payload)

        analyst = Auditor()
        result = asyncio.run(exercise(analyst, "benchmark"))
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.reading)
        self.assertIn("缺少独立的核对来源。", result.limitations)
        self.assertNotIn("single_source", result.limitations)
        self.assertEqual(result.modelCalls[-1].outcome, "insufficient")
        self.assertIn("局限代码", result.reviews[-2].detail)
        repair, review, repeat = analyst.requests[-3:]
        self.assertLessEqual(len(repair["riskChoices"]), 4)
        self.assertEqual(repair["riskChoices"].keys(), repair["computedReadings"].keys())
        self.assertEqual(repair["planMeasurements"].keys(), repair["computedReadings"].keys())
        self.assertLess(repair["planMeasurements"]["E9"]["value"], 0)
        self.assertTrue(all(set(row) == {"value", "referenceValue"} for row in repair["planMeasurements"].values()))
        self.assertTrue(any("最大回撤变化" in name for name in repair["computedReadings"].values()))
        self.assertNotIn("planMeasurements", review)
        self.assertNotIn("planMeasurements", repeat)
        self.assertTrue(any("最大回撤变化" in row["title"] for row in review["evidence"]))

    def test_plan_cannot_be_used_to_self_approve_or_skip_an_investigation(self):
        class Premature(SelectingAnalyst):
            def __init__(self, phase):
                super().__init__()
                self.phase = phase

            async def complete_json(self, system, payload):
                if payload["stage"] == self.phase:
                    return await super().complete_json(system, {
                        "planTemplate": {}, "stage": "analyze", "volumeRef": "E2",
                    })
                return await super().complete_json(system, payload)

        for phase in ("investigate", "analyze", "challenge"):
            with self.subTest(phase=phase):
                result = asyncio.run(exercise(Premature(phase), "benchmark" if phase == "investigate" else "volume"))
                self.assertEqual(result.status, "needs_review")
                self.assertIsNone(result.reading)
                self.assertFalse(any(review.outcome == "verified" for review in result.reviews))
