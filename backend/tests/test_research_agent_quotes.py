"""Use actual report archives, planner and executor on two isolated quote snapshots."""

import asyncio
from copy import deepcopy
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest import TestCase

from backend.research_agent_archive import valid_finding
from backend.research_autonomy import status, topic_page
from backend.research_agent_probe import register_sample
from backend.research_agent_quotes import quote_change
from backend.research_models import PolymarketAssociation
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_store import ResearchStore
from backend.research_tools import ResearchToolRegistry
from scripts.check_research_model import NOW, QUOTE_CASES, exercise, passed, quote_sample


class QuoteAnalyst:
    name = "synthetic-snapshot"
    max_tokens = None

    def __init__(self, direction="higher", limit="midpoint", *, omit=False):
        self.requests = []
        self.direction, self.limit, self.omit = direction, limit, omit

    async def complete_json(self, system, payload):
        self.requests.append(deepcopy(payload))
        ref = payload["quoteRef"]
        if self.omit:
            claim = lambda text: [{"text": text, "evidenceIds": [payload["triggerRefs"][0]]}]
            return json.dumps({
                "action": "final", "tracking": {"verdict": "initial", "watch": "any"},
                "reading": {
                    "headline": "核对两次快照", "summary": claim("本期读数已更新。"),
                    "risks": claim("快照之间的路径未知。"), "nextChecks": claim("下次报价核对前后差额。"),
                },
            })
        if payload.get("draft"):
            return json.dumps({"action": "final", "audit": {
                "directions": {ref: self.direction}, "counterexample": {"ref": ref, "limit": "irregular"},
            }})
        if not payload.get("planTemplate"):
            return json.dumps({"action": "final", "reading": {"summary": ["untrusted"]}})
        return json.dumps({"action": "final", "plan": {
            "basis": payload["triggerRefs"][0], "observations": {ref: self.direction},
            "risk": {"ref": ref, "direction": self.direction, "limit": self.limit},
            "follow": {"ref": ref, "test": "repeat"},
            "verdict": "inconclusive" if "previous" in payload else "initial",
        }})


class QuoteWindowTest(TestCase):
    def test_no_model_until_two_snapshots_then_publish_both_inputs_and_signed_differences(self):
        for case, direction, limit in (("prediction", "higher", "midpoint"), ("unchanged", "unchanged", "settlement"),
                                       ("funding", "lower", "snapshots")):
            with self.subTest(case=case):
                history = []
                model = QuoteAnalyst(direction, limit)
                task = asyncio.run(exercise(model, case, history=history))
                self.assertTrue(passed(case, task), (task.retryBlocked, task.limitations))
                initial, complete = history
                self.assertTrue(initial.waitingForEvidence)
                self.assertIsNone(initial.reading)
                self.assertFalse(initial.modelCalls)
                self.assertFalse(complete.waitingForEvidence)
                self.assertEqual([s.tool for s in initial.steps], ["quote_change"])
                self.assertEqual(len(model.requests), 3)
                self.assertEqual(complete.reviews[-1].directionChecks[0].direction, direction)
                self.assertNotIn("quote_change", [t["name"] for t in model.requests[0]["tools"]])
                self.assertNotIn("computedReadings", model.requests[-1])
                self.assertNotIn("收盘", complete.reading.nextChecks[0].text)
                self.assertTrue(valid_finding(complete))
                change, current, earlier = complete.steps[0].evidenceIds
                rows = {item.id: item for item in complete.evidence}
                self.assertEqual(rows[change], quote_change(complete.origin.topic, rows[current], rows[earlier]))
                self.assertEqual(rows[earlier].observedAt, initial.evidence[0].observedAt)
                for edit in (
                    lambda t: t.steps.clear(), lambda t: t.steps[0].evidenceIds.reverse(),
                    lambda t: setattr(t.evidence[-1], "value", -78.1),
                    lambda t: setattr(t.evidence[-1], "observedAt", NOW),
                    lambda t: setattr(t.evidence[1], "unit", "USD"),
                    lambda t: setattr(t.evidence[1], "title", "unrelated"),
                ):
                    altered = deepcopy(complete)
                    edit(altered)
                    self.assertFalse(valid_finding(altered))

    def test_replay_rejects_reversed_prose_and_settlement_claims_even_if_the_numbers_survive(self):
        for case, direction, limit, unsupported in (
            ("prediction", "higher", "midpoint", ("隐含概率下跌", "盘口中点下降", "事件确认发生", "实际概率上升")),
            ("funding", "lower", "snapshots", ("资金费率上涨", "资金费率持平")),
            ("unchanged", "unchanged", "settlement", ("盘口报价上升", "合约价格小幅下跌")),
        ):
            task = asyncio.run(exercise(QuoteAnalyst(direction, limit), case))
            self.assertTrue(valid_finding(task))
            for statement in unsupported:
                with self.subTest(case=case, statement=statement):
                    for field in ("headline", "summary", "risks"):
                        altered = deepcopy(task)
                        if field == "headline":
                            altered.reading.headline = statement
                        else:
                            claim = getattr(altered.reading, field)[0]
                            claim.text = statement
                            claim.evidenceIds = [altered.steps[0].evidenceIds[0]]
                        self.assertFalse(valid_finding(altered), field)

    def test_quote_change_is_required_and_wrong_sign_or_method_fails_closed(self):
        for case in QUOTE_CASES:
            wrong = "higher" if case == "unchanged" else "unchanged"
            for model in (QuoteAnalyst(omit=True), QuoteAnalyst(wrong), QuoteAnalyst("lower", "midpoint")):
                with self.subTest(case=case, omission=model.omit):
                    result = asyncio.run(exercise(model, case))
                    self.assertEqual(result.status, "needs_review")
                    self.assertIsNone(result.reading)
                    self.assertFalse(result.waitingForEvidence)
                    self.assertTrue(result.modelCalls)

    def _sequence(self, samples, model):
        store = ResearchStore()
        self.addCleanup(store.close)
        engine = SimpleNamespace(store=store, local_model=model, automatic=True)
        tasks = []
        for when, (mark, item) in samples:
            task = register_sample(engine, when, mark.id, [mark], [item])
            executor = ResearchTaskExecutor(model, ResearchToolRegistry(), engine, demo=True, clock=lambda: when)
            result = asyncio.run(executor.run(task.question, origin=task.origin, task_id=task.id, created_at=when))
            store.save_agent_task(result)
            tasks.append(store.agent_task(task.id))
            current = status(engine, when)
            self.assertEqual(current.awaitingEvidence, int(result.waitingForEvidence))
            self.assertEqual(topic_page(store, "waiting", 1).total, current.awaitingEvidence)
            self.assertEqual((current.needsAttention, topic_page(store, "attention", 1).total), (0, 0))
        return tasks

    def test_mismatched_books_and_timestamps_have_no_comparison(self):
        earlier = NOW - timedelta(minutes=12)
        for edit in (
            lambda m, q: setattr(q.polymarket, "rulesText", "新的结算口径"),
            lambda m, q: setattr(q.polymarket, "rulesText", None),
            lambda m, q: setattr(q.polymarket, "marketEndUtc", NOW + timedelta(minutes=1)),
            lambda m, q: setattr(q, "title", "另一个问题 · Yes"),
            lambda m, q: setattr(q, "title", "样例观测站是否超过阈值？ · No"),
            lambda m, q: (setattr(q, "observedAt", earlier), setattr(m, "asOf", earlier)),
            lambda m, q: (setattr(q, "observedAt", earlier - timedelta(seconds=2)), setattr(m, "asOf", q.observedAt)),
        ):
            with self.subTest(mutation=edit):
                first = quote_sample(earlier, "prediction", 44.5)
                newest = quote_sample(NOW, "prediction", 44.6)
                edit(*newest)
                model = QuoteAnalyst()
                results = self._sequence([(earlier, first), (NOW, newest)], model)
                self.assertFalse(model.requests)
                self.assertTrue(all(t.waitingForEvidence and t.status == "needs_review" for t in results))

    def test_same_value_is_still_a_new_book_and_private_mapping_is_not_sent(self):
        model = QuoteAnalyst("unchanged")
        t1 = NOW - timedelta(minutes=31)
        t2 = NOW - timedelta(minutes=9)
        snapshots = [(stamp, quote_sample(stamp, "prediction", 33.5)) for stamp in [t1, t2, NOW]]
        second = snapshots[1][1][1]
        second.polymarket.association = PolymarketAssociation(
            instruments=["XNAS:MU"], reason="个人判断请勿发送", status="confirmed",
        )
        second.instruments = ["XNAS:MU"]
        second.detail = "个人判断请勿发送"
        _, middle, last = self._sequence(snapshots, model)
        self.assertEqual((middle.status, last.status), ("completed", "completed"))
        self.assertEqual(last.origin.previousTaskId, middle.id)
        self.assertEqual(last.steps[0].evidenceIds[-1], second.id)
        self.assertEqual(last.reviews[-1].directionChecks[0].direction, "unchanged")
        prompts = json.dumps(model.requests, ensure_ascii=False)
        self.assertNotIn("个人判断", prompts)
        self.assertNotIn("XNAS:MU", prompts)
