import asyncio
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend import research_autonomy as auto
from backend.app import create_app
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DemoPolymarket
from backend.research_agent_events import _dates
from backend.research_backup import main as archive
from backend.research_investigation import prepare
from backend.research_materials import MaterialExcerpt, ResearchMaterial
from backend.research_metrics import prediction_close_at
from backend.research_models import EvidenceItem
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_sources import SourceBatch
from backend.research_store import ResearchStore
from backend.research_tools import ResearchToolRegistry
from backend.tests.test_research_autonomy import Analyst, call, final


ASSET = "XNAS:MU"
PEER = "ARCX:SPY"


class Reader(Analyst):
    ignore_event = False

    async def complete_json(self, system, payload):
        self.requests.append(payload)
        results = payload["toolResults"]
        if not results or self.ignore_event and results[-1]["tool"] == "event_window":
            return json.dumps(call("compare_report", kind="market"))
        refs = [payload["triggerRefs"][0], results[-1]["evidenceRefs"][0]]
        if "previous" in payload:
            refs.extend(payload["previous"]["refs"][:1])
        if not self.ignore_event:
            for pair in payload.get("crossChecks", []):
                refs.extend(pair["refs"])
            for event in payload.get("eventWindows", []):
                if event["status"] == "observed":
                    refs.append(event["relativeRef"] or event["returnRef"])
            refs = list(dict.fromkeys(refs))
        return json.dumps(final(refs, verdict="supported" if "previous" in payload else "initial", watch="news",
                                review=bool(payload.get("draft"))))


class DisclosureWindowTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.store = ResearchStore(self.folder / "market.db")
        self.addCleanup(self.store.close)
        self.engine = create_app(research_store=self.store).state.research
        self.now = datetime(2026, 12, 1, 17, tzinfo=UTC)
        self.engine.now = lambda: self.now
        self.engine.assets = [ASSET, PEER]
        self.markets = PredictionMarkets(DemoPolymarket(), now=self.engine.now)
        self.engine.local_model = Reader()
        self.engine.automatic = True
        self.base = asyncio.run(self.engine.run("close", self.markets))
        self.snapshots = self.store.snapshots(self.base.id)

    def publish(self, day, *, disclosure=False, gap=None, peer=True):
        session = date(2026, 11, day)
        self.now = datetime(2026, 11, day, 22, tzinfo=UTC)
        run = self.store.claim("close", self.now, None, None)
        report = self.base.model_copy(deep=True)
        report.id, report.createdAt = run.id, self.now
        report.signals, report.changes = [], []
        report.marks = [mark for mark in report.marks if mark.id == ASSET or peer and mark.id == PEER]
        by_id = {row.id: row for row in report.evidence}
        report.evidence = []
        snapshots = {}
        for mark in report.marks:
            overview = self.snapshots[mark.id].model_copy(deep=True)
            bars = [row for row in overview.bars if row.sessionDate <= session
                    and not (gap == (mark.id, row.sessionDate.day) and row.sessionDate.month == 11)]
            self.assertEqual(bars[-1].sessionDate, session)
            overview.bars = bars
            overview.marketMeta.fetchedAt = self.now
            overview.marketMeta.through = mark.asOf = prediction_close_at("equity", session)
            snapshots[mark.id] = overview
            item = by_id[mark.evidenceId]
            item.observedAt = self.now
            item.id = mark.evidenceId = f"{mark.id}-{day}"
            item.eventDate = mark.date = session
            item.value = mark.value = bars[-1].close
            report.evidence.append(item)
        if disclosure:
            report.evidence.append(EvidenceItem(
                id=f"announcement-{day}", kind="news", source="demo", nature="official", instruments=[ASSET],
                title="公司经营更新", observedAt=self.now, publishedAt=self.now - timedelta(days=1),
                material=ResearchMaterial(excerpts=[MaterialExcerpt(
                    label="经营更新", text="对照期采用一致口径。", url="https://example.org/announcement",
                )]),
            ))
        self.store.finish(run, self.now, report=report, snapshots=snapshots, batch=SourceBatch())
        return [task for task in auto.scan(self.engine, self.now, 20, demo=True) if task.origin.topic == ASSET]

    def execute(self, queued, *, ignore_event=False):
        model = Reader()
        model.ignore_event = ignore_event
        executor = ResearchTaskExecutor(model, ResearchToolRegistry(), self.engine, clock=self.engine.now)
        task = asyncio.run(executor.run(queued.question, task_id=queued.id, created_at=queued.createdAt, origin=queued.origin))
        self.store.save_agent_task(task)
        self.assertEqual(task.status, "needs_review" if ignore_event else "completed", task.limitations)
        self.assertIsNone(self.store.agent_task(task.id).retryBlocked)
        self.requests = model.requests
        return task

    def start(self):
        initial, = self.publish(19, disclosure=True)
        task = self.execute(initial)
        self.assertEqual(task.tracking.watch, "news")
        self.assertEqual([e.status for e in task.eventWindows], ["pending", "pending"])
        self.assertEqual([e.endDate for e in task.eventWindows], [date(2026, 11, 23), date(2026, 11, 30)])
        for event in task.eventWindows:
            self.assertEqual(event.availableAt, self.now)
            self.assertEqual(event.entryDate, date(2026, 11, 20))
            self.assertEqual(event.sourceTaskId, task.id)
            self.assertEqual(event.sourceEvidenceId, "announcement-19")
        self.assertFalse(self.publish(20))
        return task

    def test_disclosure_wakes_news_only_watch_after_one_then_five_full_intervals(self):
        first = self.start()
        pending, = self.publish(23)
        self.assertIn("公告后复盘", pending.origin.reason)
        self.assertEqual(pending.priority, 55)
        follow = self.execute(pending)
        self.assertEqual([e.status for e in follow.eventWindows], ["observed", "pending"])
        self.assertEqual((follow.steps[0].requestedBy, follow.steps[0].tool), ("system", "event_window"))
        payload = self.requests[0]
        self.assertNotIn("event_window", {tool["name"] for tool in payload["tools"]})
        self.assertNotIn(first.id, json.dumps(payload))
        self.assertTrue(payload["eventWindows"][0]["relativeRef"].startswith("E"))
        self.assertFalse(self.publish(24))
        last, = self.publish(30)
        result = self.execute(last)
        event, = result.eventWindows
        self.assertEqual(event.sourceTaskId, first.id)
        self.assertEqual(event.sessions, 5)
        items = {row.id: row for row in result.evidence}
        spread = items[event.relativeEvidenceId]
        self.assertEqual(len(spread.calculation.window.pairedReturns), 5)
        self.assertEqual(spread.instruments, [ASSET, PEER])
        self.assertNotIn(date(2026, 11, 26), [row.sessionDate for row in spread.calculation.window.pairedReturns])
        self.assertEqual(items[event.returnEvidenceId].eventDate, date(2026, 11, 30))
        self.assertEqual(auto.topic_page(self.store, "all", 1, ASSET).items[0].eventWindows, [event])
        self.assertEqual(self.store.agent_task(first.id).eventWindows[0].status, "pending")
        self.assertFalse(auto.scan(self.engine, self.now, 20, demo=True))
        for problem in ("wrong_count", "unregistered", "missing_input"):
            altered = result.model_copy(deep=True)
            if problem == "wrong_count":
                altered.steps[0].output["windows"] += 1
            elif problem == "unregistered":
                altered.eventWindows = []
            else:
                altered.steps[0].evidenceIds.pop()
            self.store.save_agent_task(altered)
            self.assertEqual(self.store.agent_task(result.id).retryBlocked, "invalid_archive", problem)
        altered = result.model_copy(deep=True)
        modified = next(row for row in altered.evidence if row.id == event.relativeEvidenceId)
        modified.calculation.window.pairedReturns[1].leftReturn += 0.004
        self.store.save_agent_task(altered)
        self.assertEqual(self.store.agent_task(last.id).retryBlocked, "invalid_archive")
        items[event.returnEvidenceId].value += 0.5
        self.store.save_agent_task(result)
        self.assertEqual(self.store.agent_task(last.id).retryBlocked, "invalid_archive")

    def test_after_pause_measures_the_registered_window_instead_of_the_latest_close(self):
        self.start()
        queued, = self.publish(30)
        follow = self.execute(queued)
        short, long = follow.eventWindows
        price = {row.sessionDate: row.close for row in self.snapshots[ASSET].bars}
        for event in (short, long):
            expected = (price[event.endDate] / price[event.entryDate] - 1) * 100
            reading = next(row for row in follow.evidence if row.id == event.returnEvidenceId)
            self.assertAlmostEqual(reading.value, expected)
        self.assertEqual(short.endDate, date(2026, 11, 23))
        # Removing just the second comparison cannot be masked by the first one's citations.
        for claim in [*follow.reading.summary, *follow.reading.risks]:
            claim.evidenceIds = [ref for ref in claim.evidenceIds
                                 if ref not in (long.returnEvidenceId, long.relativeEvidenceId)] or [short.returnEvidenceId]
        self.store.save_agent_task(follow)
        self.assertEqual(self.store.agent_task(follow.id).retryBlocked, "invalid_archive")

    def test_missing_benchmark_does_not_invalidate_actual_price_and_no_invented_market_comparison(self):
        self.start()
        queued, = self.publish(23, gap=(PEER, 20))
        event = self.execute(queued).eventWindows[0]
        self.assertEqual(event.status, "observed")
        self.assertIsNone(event.relativeEvidenceId)
        self.assertIsNotNone(event.returnEvidenceId)

    def test_missing_event_window_is_retried_exactly_after_data_recovers(self):
        self.start()
        queued, = self.publish(23, gap=(ASSET, 20))
        missed = self.execute(queued)
        self.assertEqual([event.status for event in missed.eventWindows], ["missing", "pending"])
        next_task, = self.publish(24)
        task = self.execute(next_task)
        short, long = task.eventWindows
        self.assertEqual((short.status, short.endDate), ("observed", date(2026, 11, 23)))
        self.assertEqual(short.sourceTaskId, missed.eventWindows[0].sourceTaskId)
        self.assertEqual(long.status, "pending")
        self.assertFalse(self.publish(25))

    def test_missing_primary_sessions_never_publish_incomplete_metrics(self):
        self.start()
        queued, = self.publish(30, gap=(ASSET, 23))
        result = self.execute(queued)
        self.assertEqual([event.status for event in result.eventWindows], ["missing", "missing"])
        self.assertFalse(any(event.returnEvidenceId for event in result.eventWindows))
        self.assertFalse(any(step.tool == "event_window" for step in result.steps))

    def test_new_result_requires_direct_citation_even_when_another_tool_can_answer(self):
        self.start()
        queued, = self.publish(23)
        self.assertEqual(prepare(self.store, queued.origin, demo=True).events[0].status, "observed")
        result = self.execute(queued, ignore_event=True)
        self.assertIn("eventWindows", result.reviews[-1].detail)
        self.assertIsNone(result.reading)

    def test_wal_backup_preserves_original_source_and_observed_window_in_read_only_mode(self):
        from fastapi.testclient import TestClient

        first = self.start()
        queued, = self.publish(23)
        done = self.execute(queued)
        backup, restored = self.folder / "copy.db", self.folder / "restored.db"
        archive(["backup", "--source", str(self.folder / "market.db"), str(backup)])
        archive(["restore", str(backup), str(restored)])
        before = restored.read_bytes()
        frozen = ResearchStore(restored, read_only=True)
        app = create_app(research_store=frozen)
        app.state.research.local_model = Reader()
        root = "/api/v1/research/agent/tasks"
        with TestClient(app) as client:
            view = client.get(root, params={"compact": True, "topicHistory": ASSET, "topicFilter": "events"}).json()
            self.assertEqual(view["automation"]["state"], "read_only")
            self.assertEqual(view["automation"]["completed"], 2)
            self.assertTrue(view["automation"]["policy"]["paused"])
            self.assertFalse(view["automation"]["policy"]["allowAcp"])
            self.assertEqual(view["topics"]["total"], 2)
            self.assertEqual(view["topics"]["unverifiedOnPage"], 0)
            observation = view["topics"]["items"][0]["eventWindows"][0]
            self.assertEqual(observation["sourceTaskId"], first.id)
            self.assertEqual(observation["status"], "observed")
            saved = client.get(root + "/" + done.id).json()
            self.assertEqual(saved["evidence"], done.model_dump(mode="json")["evidence"])
            self.assertEqual(client.post(root + "/" + done.id + "/retry").status_code, 409)
        self.assertFalse(app.state.research.local_model.requests)
        self.assertEqual(restored.read_bytes(), before)

    def test_event_clocks_cover_half_day_intraday_and_crypto_midnight(self):
        midday = datetime(2026, 11, 27, 16, tzinfo=UTC)
        self.assertEqual(_dates("equity", midday, 1), (date(2026, 11, 30), date(2026, 12, 1)))
        self.assertEqual(_dates("crypto", midday, 1), (date(2026, 11, 28), date(2026, 11, 29)))
        self.assertEqual(_dates("crypto", midday.replace(hour=0), 1), (date(2026, 11, 27), date(2026, 11, 28)))
