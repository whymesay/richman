"""End-to-end signal checks use frozen daily volume, including actual zero observations."""

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend.crypto import CryptoMarketProvider
from backend.demo import DemoUsEquityProvider
from backend.market import overview_for
from backend.research_agent_archive import valid_finding
from backend.research_analysis import find_signals, price_marks
from backend.research_autonomy import scan
from backend.research_investigation import prepare
from backend.research_models import Reading, ResearchReport
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_sources import SourceBatch
from backend.research_store import ResearchStore
from backend.research_tools import ResearchToolRegistry
from backend.tests.test_research_autonomy import NOW, Analyst, call, final


class VolumeSignalTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.engine = SimpleNamespace(store=self.store, local_model=Analyst(), automatic=True)

    def sample(self, *, crypto=False, last=300):
        asset = "CRYPTO:BTC-USD" if crypto else "XNAS:MU"
        provider = CryptoMarketProvider() if crypto else DemoUsEquityProvider()
        instrument = next(row for row in provider.instruments() if row.id == asset)
        data = provider.snapshot(asset)
        # Mean of the preceding 20 observations is 95. The first day really traded zero.
        bars = list(data.bars[:-21]) + [
            bar.model_copy(update={"volume": n * 10 if n < 20 else last})
            for n, bar in enumerate(data.bars[-21:])
        ]
        snapshot = overview_for(instrument, replace(data, bars=bars))
        snapshots = {asset: snapshot}
        marks, evidence = price_marks(snapshots, "close", NOW)
        run = self.store.claim("close", NOW, None, None)
        report = ResearchReport(
            id=run.id, period="close", createdAt=NOW, previousId=None, taskId=None, method="rules", model=None,
            statusLabel="测试", focus=[], marks=marks, changes=[], evidence=evidence, sources=[], events=[],
            signals=find_signals(marks, snapshots), relationships=[], analogues=[], theses=[], calendar=[], limitations=[],
            reading=Reading(headline="测试", summary=[], risks=[], nextChecks=[]),
        )
        self.store.finish(run, NOW, report=report, snapshots=snapshots, batch=SourceBatch())
        job, = scan(self.engine, NOW, 1, demo=True)
        return job, snapshot

    def execute(self, job, reader):
        worker = ResearchTaskExecutor(reader, ResearchToolRegistry(), self.engine, demo=True, clock=lambda: NOW)
        return asyncio.run(worker.run(job.question, origin=job.origin, task_id=job.id, created_at=NOW))

    def test_equities_recompute_signal_before_the_first_request_and_reject_tampered_inputs(self):
        job, _ = self.sample()
        reader = Analyst()
        done = self.execute(job, reader)
        self.assertEqual(done.status, "completed", done.limitations)
        self.assertEqual(done.steps[0].tool, "volume_window")
        self.assertEqual(done.steps[0].requestedBy, "system")
        payload = reader.requests[0]
        self.assertNotIn("volume_window", {tool["name"] for tool in payload["tools"]})
        self.assertEqual(payload["volumeRef"], payload["toolResults"][0]["evidenceRefs"][0])
        self.assertEqual(payload["toolResults"][0]["data"]["baselineMean"], 95)
        plan = payload["finalTemplate"]["reading"]["summary"][0]["evidenceIds"]
        self.assertEqual(plan, [payload["triggerRefs"][0], payload["volumeRef"]])
        self.store.save_agent_task(done)
        saved = self.store.agent_task(job.id)
        ratio = saved.evidence[1]
        self.assertAlmostEqual(ratio.value, 300 / 95)
        self.assertIn(ratio.id, saved.reading.summary[0].evidenceIds)
        raw = saved.evidence[2:]
        self.assertEqual(len(raw), 21)
        self.assertEqual([item.id for item in raw], ratio.calculation.inputEvidenceIds)
        self.assertTrue(all(row.kind == "volume" and row.unit == "股" for row in raw))
        self.assertEqual((raw[0].value, raw[-1].value), (0, 300))
        self.assertTrue(valid_finding(saved))
        self.assertTrue(saved.origin.volumeSignal)
        hidden = saved.model_copy(deep=True)
        for claim in [*hidden.reading.summary, *hidden.reading.risks]:
            claim.evidenceIds = [hidden.origin.evidenceIds[0]]
        self.store.save_agent_task(hidden)
        self.assertIsNone(self.store.latest_agent_finding())
        self.assertEqual(self.store.agent_tasks(compact=True)[0].retryBlocked, "invalid_archive")
        for attr, value in (("source", "other"), ("eventDate", raw[8].eventDate), ("value", 999), ("unit", "USD")):
            altered = saved.model_copy(deep=True)
            setattr(altered.evidence[5], attr, value)
            self.assertFalse(valid_finding(altered), attr)
        saved.evidence[1].value += 0.01
        self.assertFalse(valid_finding(saved))

    def test_crypto_preserves_base_units_and_includes_weekends(self):
        job, _ = self.sample(crypto=True, last=190)
        done = self.execute(job, Analyst())
        self.assertEqual(done.status, "completed", done.limitations)
        self.assertEqual(done.evidence[1].value, 2)
        self.assertTrue(all(row.unit == "BTC" for row in done.evidence[2:]))
        self.assertEqual((done.evidence[-1].eventDate - done.evidence[2].eventDate).days, 20)

    def test_refuse_gaps_missing_units_stale_indicators_and_zero_denominator_without_a_model_call(self):
        job, snapshot = self.sample()
        for reason in ("missing", "zero", "gap", "indicator", "wrong_signal"):
            with self.subTest(reason=reason):
                wrong = snapshot.model_copy(deep=True)
                if reason == "missing":
                    wrong.bars[-6].volume = None
                elif reason == "zero":
                    for row in wrong.bars[:-1]:
                        row.volume = 0
                elif reason == "gap":
                    wrong.bars.pop(-10)
                elif reason == "wrong_signal":
                    wrong.bars[-1].volume = 95
                    wrong.indicators[-1].relativeVolume20 = 1
                else:
                    wrong.indicators[-1].volumeAvg20 += 1
                with patch.object(self.store, "report_snapshot", return_value=wrong):
                    reader = Analyst()
                    done = self.execute(job, reader)
                    self.assertEqual(done.status, "needs_review", done.limitations)
                    self.assertFalse(reader.requests)
                    self.assertIsNone(done.reading)

    def test_unrelated_comparison_cannot_substitute_for_a_volume_trigger(self):
        class AvoidVolume(Analyst):
            async def complete_json(self, system, payload):
                if len(payload["toolResults"]) == 1:
                    return json.dumps(call())
                return json.dumps(final([payload["triggerRefs"][0], payload["toolResults"][-1]["evidenceRefs"][0]]))

        job, _ = self.sample()
        task = self.execute(job, AvoidVolume())
        self.assertEqual(task.status, "needs_review")
        self.assertIn("volumeRef", task.reviews[-1].detail)

    def test_ordinary_days_offer_the_tool_without_requiring_it(self):
        job, _ = self.sample(last=0)
        investigation = prepare(self.store, job.origin, demo=True)
        self.assertFalse(investigation.volume_signal)
        result = investigation.registry.call("volume_window", {}, SimpleNamespace(scopes={"public"}))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.evidence[0].value, 0)
        self.assertEqual(self.execute(job, Analyst()).steps[0].tool, "price_window")
