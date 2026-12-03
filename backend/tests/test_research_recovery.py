import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from requests import Response

from backend.market import US_EQUITY_INSTRUMENTS
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, Book, DemoPolymarket
from backend.research import ResearchEngine, next_run
from backend.research_models import MonitorDraft, ThesisDraft, ThesisHypothesis
from backend.research_sources import SourceBatch
from backend.research_store import ResearchStore
from backend.tests.test_research_terminal import timing_snapshot


CLOSE = datetime(2025, 11, 28, 18, 20, tzinfo=UTC)
NEXT_CLOSE = datetime(2025, 12, 1, 21, 20, tzinfo=UTC)
MU = "XNAS:MU"


class ResearchRecoveryTest(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {}, clear=True))
        self.database = Path(directory) / "research.sqlite3"
        self.now = CLOSE
        self.markets = PredictionMarkets(DemoPolymarket(), now=lambda: self.now, elapsed=lambda: self.now.timestamp())

    def make_engine(self, *, priced=False):
        instrument = next(item for item in US_EQUITY_INSTRUMENTS if item.id == MU)
        snapshot = timing_snapshot(instrument, "alpaca", CLOSE - timedelta(minutes=20),
                                   [(date(2025, 11, 26), 100), (CLOSE.date(), 106)]) if priced else None
        sources = Mock(collect=Mock(return_value=SourceBatch()))
        return ResearchEngine(ResearchStore(self.database), {MU: instrument} if priced else {}, lambda _: snapshot,
                              sources=sources, clock=lambda: self.now)

    async def test_early_close_failure_retries_in_same_session_after_reopening_database(self):
        engine = self.make_engine()
        draft = MonitorDraft(name="固定时钟盘后任务", period="close", trigger="close")
        due = next_run(draft, CLOSE - timedelta(seconds=1))
        self.assertEqual(due, CLOSE)
        monitor = engine.store.save_monitor(draft, due)
        engine.sources.collect.side_effect = RuntimeError("fixture source unavailable")

        await engine._run_due_monitors(self.markets)
        failed, = engine.store.runs()
        self.assertEqual((failed.status, failed.reason, failed.retryAttempt), ("failed", "research_failed", 0))
        self.assertEqual(engine.store.history(10), [])
        self.assertEqual(engine.store.monitor(monitor.id).nextRunAt, NEXT_CLOSE)
        engine.store.close()

        restarted = self.make_engine()
        retry_at = CLOSE + timedelta(minutes=5)
        waiting = restarted.store.monitor(monitor.id)
        self.assertEqual((waiting.nextRetryAt, waiting.lastError, waiting.lastSuccessAt), (retry_at, "research_failed", None))
        self.now = retry_at - timedelta(seconds=1)
        await restarted._run_due_monitors(self.markets)
        self.assertEqual([run.id for run in restarted.store.runs()], [failed.id])
        self.now = retry_at
        await restarted._run_due_monitors(self.markets)
        completed, previous = restarted.store.runs()
        report = restarted.store.report(completed.id)
        self.assertEqual((completed.status, completed.retryAttempt, previous.id), ("completed", 1, failed.id))
        self.assertEqual((report.createdAt, report.taskId, report.period), (retry_at, monitor.id, "close"))
        resumed = restarted.store.monitor(monitor.id)
        self.assertEqual((resumed.lastSuccessAt, resumed.nextRunAt), (retry_at, NEXT_CLOSE))
        self.assertEqual((resumed.nextRetryAt, resumed.lastError, resumed.retryCount), (None, None, 0))
        self.now += timedelta(seconds=30)
        await restarted._run_due_monitors(self.markets)
        self.assertEqual([row.id for row in restarted.store.history(10)], [report.id])

    async def test_interrupted_scheduled_run_is_recovered_and_retry_limit_is_persisted(self):
        engine = self.make_engine()
        monitor = engine.store.save_monitor(MonitorDraft(name="中断盘后任务", period="close", trigger="close"), self.now)
        interrupted = engine.store.claim(monitor.period, self.now, monitor, NEXT_CLOSE)
        engine.store.close()
        restarted = self.make_engine()
        restarted.sources.collect.side_effect = RuntimeError("fixture source unavailable")

        self.now += timedelta(minutes=20)
        await restarted._run_due_monitors(self.markets)
        failed, = restarted.store.runs()
        self.assertEqual((failed.id, failed.status, failed.reason), (interrupted.id, "failed", "run_interrupted"))
        for attempt in range(1, 4):
            next_retry = restarted.store.monitor(monitor.id).nextRetryAt
            self.assertEqual(next_retry, self.now + timedelta(minutes=5))
            self.now = next_retry
            await restarted._run_due_monitors(self.markets)
            failure = restarted.store.runs()[0]
            self.assertEqual((failure.status, failure.retryAttempt), ("failed", attempt))
        state = restarted.store.monitor(monitor.id)
        self.assertEqual((state.retryCount, state.nextRetryAt, state.nextRunAt), (3, None, NEXT_CLOSE))
        self.now += timedelta(minutes=5)
        await restarted._run_due_monitors(self.markets)
        self.assertEqual(len(restarted.store.runs()), 4)
        self.assertEqual(restarted.store.history(10), [])

    async def test_probability_retry_compares_against_last_completed_observation(self):
        class Source(DemoPolymarket):
            move = Decimal("0")

            async def book(self, condition_id, asset_id):
                book = await super().book(condition_id, asset_id)
                return Book(book.bid + self.move, book.ask + self.move)

        source = Source()
        markets = PredictionMarkets(source, now=lambda: self.now, elapsed=lambda: self.now.timestamp())
        engine = self.make_engine()
        monitor = engine.store.save_monitor(MonitorDraft(name="概率观察", trigger="probability", intervalMinutes=30,
                                                         conditionId=DEMO_OPEN), self.now)
        await engine._run_due_monitors(markets)
        self.assertEqual(engine.store.runs()[0].status, "skipped")
        mark_id = f"{DEMO_OPEN}:Yes"
        baseline = engine.store.probability_observation(monitor.id, mark_id)
        self.now += timedelta(minutes=30)
        source.move = Decimal("0.15")
        engine.sources.collect.side_effect = [RuntimeError("fixture source unavailable"), SourceBatch()]
        await engine._run_due_monitors(markets)
        self.assertEqual(engine.store.runs()[0].status, "failed")
        self.assertEqual(engine.store.probability_observation(monitor.id, mark_id), baseline)
        self.now += timedelta(minutes=5)
        await engine._run_due_monitors(markets)
        report = engine.store.latest(task_id=monitor.id)
        signal, = (item for item in report.signals if item.kind == "probability")
        self.assertEqual(signal.evidenceIds[1], baseline.evidenceId)
        self.assertAlmostEqual(report.changes[0].delta, 15)

    async def test_restart_retries_only_rejected_channel_using_original_report(self):
        telegram = "tgram://123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi/-1001234567890"
        feishu = "feishu://00000000-0000-4000-8000-000000000001?optional=yes"
        base_url = "https://richman.example.test"
        self.enterContext(patch.dict("os.environ", {"RICHMAN_RESEARCH_NOTIFICATION_URLS": f"{telegram}\n{feishu}",
                                                   "RICHMAN_RESEARCH_APP_URL": base_url}))
        self.enterContext(patch.object(logging.getLogger("apprise"), "disabled"))
        calls = []
        refuse = True

        def respond(_session, request, **_options):
            channel = urlsplit(request.url).hostname
            payload = json.loads(request.body)
            response = Response()
            response.status_code = 200
            if channel == "api.telegram.org":
                body = payload["text"]
                response._content = b'{"ok":true,"result":{"message_id":42}}'
            else:
                self.assertEqual(channel, "open.feishu.cn")
                body = payload["content"]["text"]
                response._content = json.dumps({"code": 19024 if refuse else 0}).encode()
            calls.append((channel, body))
            return response

        with patch("requests.sessions.Session.send", autospec=True, side_effect=respond):
            engine = self.make_engine(priced=True)
            thesis = engine.store.save_thesis(ThesisDraft(title="存储行业供需", instruments=[MU],
                                                         hypotheses=[ThesisHypothesis(text="检查价格波动")]), self.now)
            monitor = engine.store.save_monitor(MonitorDraft(name="美光盘后监控", period="close", trigger="close",
                                                             thesisId=thesis.id, notify=True), self.now)
            await engine._run_due_monitors(self.markets)
            report = engine.store.latest(task_id=monitor.id)
            signal, = report.signals
            row, = engine.store.runs()
            self.assertEqual((row.id, row.status), (report.id, "completed"))
            self.assertCountEqual([(item.channel, item.status, item.attempts) for item in row.deliveries],
                                  [("Telegram", "pending", 0), ("Feishu", "pending", 0)])
            self.assertEqual(calls, [])

            await engine.deliver_notifications()
            row, = engine.store.runs()
            self.assertEqual(row.status, "completed")
            delivered = {item.channel: item for item in row.deliveries}
            self.assertEqual((delivered["Telegram"].status, delivered["Telegram"].sentAt), ("sent", CLOSE))
            self.assertEqual((delivered["Feishu"].status, delivered["Feishu"].nextAttemptAt), ("retry", CLOSE + timedelta(minutes=5)))
            self.assertEqual({item.signalId for item in row.deliveries}, {signal.id})
            self.assertCountEqual([host for host, _ in calls], ["api.telegram.org", "open.feishu.cn"])
            original = dict(calls)
            self.assertEqual(original["api.telegram.org"], original["open.feishu.cn"])
            for text in (MU, "单日波动", "+6.00%", "达到 3% 筛选阈值", thesis.title, f"{base_url}/history/{report.id}"):
                self.assertIn(text, original["open.feishu.cn"])
            engine.store.close()

            with patch.dict("os.environ", {"RICHMAN_RESEARCH_NOTIFICATION_URLS": f"{feishu}\n{telegram}",
                                           "RICHMAN_RESEARCH_APP_URL": "https://changed.example.test"}):
                restarted = self.make_engine()
                other_worker = self.make_engine()
            refuse = False
            self.now = CLOSE + timedelta(minutes=5, seconds=-1)
            await restarted.deliver_notifications()
            self.assertEqual(len(calls), 2)
            self.now += timedelta(seconds=1)
            await asyncio.gather(restarted.deliver_notifications(), other_worker.deliver_notifications())
            self.assertEqual(calls[2:], [("open.feishu.cn", original["open.feishu.cn"])])
            self.assertEqual(restarted.store.report(report.id), report)
            self.assertEqual([item.id for item in restarted.store.history(10)], [report.id])
            row, = restarted.store.runs()
            self.assertEqual((row.id, row.status), (report.id, "completed"))
            self.assertCountEqual([(item.channel, item.status, item.attempts, item.nextAttemptAt) for item in row.deliveries],
                                  [("Telegram", "sent", 1, None), ("Feishu", "sent", 2, None)])
