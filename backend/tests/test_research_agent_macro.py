"""Two-vintage release arithmetic, task publication and replay of archived raw points."""

import asyncio
from copy import deepcopy
from datetime import timedelta
import json
from unittest import TestCase

from backend.research_agent_archive import valid_finding
from backend.research_agent_macro import ACROSS, REVISION, WITHIN, macro_change, macro_path_issue, revision_output
from backend.research_analysis import macro_evidence
from backend.research_models import Claim, EvidenceItem, Reading
from backend.research_sources import MacroPoint, _series
from scripts.check_research_model import NOW, exercise, passed


class ReleaseModel:
    name = "synthetic-test"
    max_tokens = None

    def __init__(self, fault=None):
        self.requests = []
        self.fault = fault

    async def complete_json(self, system, payload):
        self.requests.append(deepcopy(payload))
        refs = payload["revisionRefs"]
        signs = dict(zip(refs, ("lower", "higher", "lower")))
        if payload.get("draft"):
            if self.fault == "audit":
                signs[refs[0]] = "higher"
            return json.dumps({"action": "final", "audit": {
                "directions": signs, "counterexample": {"ref": refs[0], "limit": "publication"},
            }})
        if not payload.get("planTemplate"):
            return json.dumps({"action": "final", "reading": {"summary": ["invalid"]}})
        plan = deepcopy(payload["planTemplate"]["plan"])
        plan["observations"] = signs
        if self.fault == "omitted":
            del signs[refs[-1]]
        elif self.fault == "wrong":
            signs[refs[1]] = "lower"
        plan["risk"] = {"ref": refs[0], "direction": "lower", "limit": "revision"}
        plan["follow"] = {"ref": refs[0], "test": "change"}
        return json.dumps({"action": "final", "plan": plan})


class MacroPathTest(TestCase):
    def test_streak_requires_each_cited_move_and_same_vintage(self):
        series = [
            EvidenceItem(id=str(index), kind="macro", source="fred:DGS2", title="短期利率", unit="%",
                         value=value, eventDate=(NOW - timedelta(days=3-index)).date(), observedAt=NOW)
            for index, value in enumerate([4.2, 4.3, 4.2, 4.1])
        ]
        change = macro_change("DGS2", series)
        stale = series[2].model_copy(update={"id": "old", "value": 4.25, "observedAt": NOW - timedelta(days=1)})
        by_id = {row.id: row for row in [*series, change, stale]}

        def issue(text, refs, next_check=None):
            row = Claim(text=text, evidenceIds=refs)
            reading = Reading(headline="最新利率回落", summary=[row], risks=[],
                              nextChecks=[Claim(text=next_check, evidenceIds=refs)] if next_check else [])
            return macro_path_issue(reading, by_id, "DGS2")

        self.assertIsNone(issue("利率连续两次下降。", ["1", "2", "3"]))
        self.assertIn("逐次", issue("利率连续两次下降后持平。", ["0", "1", "2", "3"]))
        self.assertIn("逐次", issue("利率连续两次下降。", ["1", "old", "3"]))
        self.assertIn("逐次", issue("利率连续三次下降。", ["0", "1", "2", "3"]))
        self.assertIn("逐次", issue("利率连续两次上升。", ["1", "2", "3"]))
        self.assertIn("逐次", issue("利率连续两次下降。", [change.id]))
        self.assertIsNone(issue("此前曾连续一次上升。", ["0", "1"]))
        self.assertIn("净变化", issue("相隔3次观测下降，下行趋势尚未逆转。", [change.id]))
        self.assertIsNone(issue("相隔3次观测下降，不能说明趋势延续。", [change.id]))
        query = "下期是否跌破此前三次观测窗口的低点。"
        self.assertIn("高低点", issue("利率下降。", [change.id], query))
        self.assertIsNone(issue("利率下降。", [change.id, "1", "2"], query))
        strict = "下期核对利率是否高于此前下跌前的水平，以判断是否完全收复跌幅。"
        self.assertIn("起点", issue("利率下降。", [change.id], strict))
        self.assertIsNone(issue("利率下降。", [change.id], strict.replace("高于", "达到或高于")))
        by_id["0"] = series[0].model_copy(update={"value": 4.0})
        by_id["1"] = series[1].model_copy(update={"value": 4.1})
        self.assertIsNone(issue("收益率连续两次观测上升后，最新一次观测小幅回落。", ["0", "1", "2", "3"]))
        self.assertIn("逐次", issue("收益率连续两次观测上升。", ["0", "1", "2", "3"]))


class MacroRevisionTest(TestCase):
    def test_revision_reverses_the_direction_compared_to_the_previously_archived_release(self):
        model = ReleaseModel()
        task = asyncio.run(exercise(model, "revision"))
        self.assertTrue(passed("revision", task), (task.limitations, task.retryBlocked))
        self.assertTrue(valid_finding(task))
        step, = task.steps
        self.assertEqual((step.requestedBy, step.tool, step.status), ("system", "macro_revision", "ok"))
        self.assertFalse(step.output["samePeriod"])
        self.assertNotEqual(step.output["previousReportId"], task.origin.reportId)
        self.assertNotIn(step.output["previousReportId"], json.dumps(model.requests))
        self.assertNotIn("macro_revision", [row["name"] for row in model.requests[0]["tools"]])
        rows = {item.id: item for item in task.evidence}
        revised, change, net, old, new, latest = [rows[ref] for ref in step.evidenceIds]
        self.assertEqual([row.value for row in (old, new, latest)], [4.3, 4.0, 4.2])
        self.assertEqual(old.eventDate, new.eventDate)
        self.assertLess(new.eventDate, latest.eventDate)
        self.assertAlmostEqual(revised.value + change.value, net.value)
        for metric, formula, a, b in (
            (revised, REVISION, new, old), (change, WITHIN, latest, new), (net, ACROSS, latest, old),
        ):
            self.assertEqual(metric.calculation.formula, formula)
            self.assertEqual(metric.calculation.inputEvidenceIds, [a.id, b.id])
        self.assertEqual(task.crossChecks[0].evidenceIds, [change.id, net.id])
        self.assertEqual([item.direction for item in task.reviews[-1].directionChecks], ["lower", "higher", "lower"])
        self.assertIn("统计数据", task.reading.nextChecks[0].text)
        for edit in (
            lambda t: t.steps.clear(),
            lambda t: t.steps[0].output.update(previousReportId="other"),
            lambda t: t.steps[0].output["vintageDates"].reverse(),
            lambda t: t.steps[0].evidenceIds.reverse(),
            lambda t: t.crossChecks.clear(),
            lambda t: setattr(t.reading, "headline", "前值被上修"),
            lambda t: setattr(t.reading, "headline", "同版相邻观测变化为负"),
            lambda t: setattr(t.reading, "headline", "跨报告净变化为正"),
            lambda t: setattr(t.reading, "headline", "失业率高于市场预期"),
            lambda t: setattr(t.reading, "headline", "旧版读数就是首次发布值"),
            lambda t: t.reading.summary[0].evidenceIds.remove(net.id),
            lambda t: setattr(t.evidence[-1], "value", 7),
            lambda t: setattr(t.evidence[-1], "unit", "指数点"),
            lambda t: setattr(t.evidence[1], "title", "未修订值"),
            lambda t: setattr(t.evidence[2], "value", -change.value),
        ):
            altered = deepcopy(task)
            edit(altered)
            self.assertFalse(valid_finding(altered))

    def test_revision_does_not_invent_a_new_observation(self):
        task = asyncio.run(exercise(ReleaseModel(), "correction"))
        self.assertTrue(passed("correction", task), task.limitations)
        self.assertTrue(task.steps[0].output["samePeriod"])
        self.assertEqual(len(task.evidence), 3)
        self.assertFalse(task.crossChecks)
        self.assertFalse(task.comparison)
        self.assertEqual(len({row.eventDate for row in task.evidence}), 1)

    def test_review_and_initial_analyst_must_both_get_the_entire_decomposition_right(self):
        for fault in ("omitted", "wrong", "audit"):
            result = asyncio.run(exercise(ReleaseModel(fault), "revision"))
            self.assertEqual(result.status, "needs_review", fault)
            self.assertIsNone(result.reading)

    def test_incompatible_versions_do_not_establish_revisions(self):
        day = NOW.date() - timedelta(days=72)
        series = _series("UNRATE", [])

        def point(period, stamp, amount, *, source="fred:UNRATE"):
            value = MacroPoint(date=period, vintageDate=stamp.date(), value=amount)
            return macro_evidence(series, value, stamp, source)

        old = point(day, NOW - timedelta(days=15), 4.3)
        revised = point(day, NOW, 4.0)
        current = point(day + timedelta(days=31), NOW, 4.2)
        self.assertIsNotNone(revision_output("UNRATE", NOW, "prev", old, revised, current))
        for before, after, latest in (
            (old, point(day, NOW, 4.3), current),
            (old, point(day, NOW, 4.0, source="gdelt_cloud:macro:UNRATE"), current),
            (old, point(day + timedelta(days=1), NOW, 4.0), current),
            (old, point(day, NOW + timedelta(days=1), 4.0), current),
            (old, revised, point(day + timedelta(days=31), NOW - timedelta(days=11), 4.2)),
            (old, revised, point(day - timedelta(days=31), NOW, 4.2)),
            (revised, old, current),
        ):
            self.assertIsNone(revision_output("UNRATE", NOW, "prev", before, after, latest))
        self.assertIsNone(revision_output("CPIAUCSL", NOW, "prev", old, revised, current))
