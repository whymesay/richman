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

from backend.integrations import IntegrationEdit
from backend.market import US_EQUITY_INSTRUMENTS
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, Book, DemoPolymarket, UpstreamUnavailable
from backend.research import ResearchEngine, next_run
from backend.research_materials import ResearchMaterial, filing_financials
from backend.research_models import MonitorDraft, ThesisDraft, ThesisHypothesis
from backend.research_sources import SourceBatch, SourceDocument
from backend.research_store import ResearchConflict, ResearchStore
from backend.tests.test_research_materials import CIK, QUARTER, QUARTER_URL, quarter_html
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

    async def test_first_publication_retries_without_blocking_due_monitors_or_reseeding(self):
        engine = self.make_engine(priced=True)
        engine.automatic = True
        self.addCleanup(engine.store.close)
        original = engine._produce
        attempts = []
        ticks = []

        async def produce(run, *args):
            attempts.append(run)
            if len(attempts) <= 2:
                raise TimeoutError
            return await original(run, *args)

        real_sleep = asyncio.sleep

        async def advance(seconds):
            if seconds != 30:
                return await real_sleep(seconds)
            ticks.append(self.now)
            self.now += timedelta(seconds=30)
            if len(ticks) == 5:
                engine.automatic = False

        with patch.object(engine, "seed_monitors", wraps=engine.seed_monitors) as seed, \
                patch.object(engine, "_produce", produce), patch.object(engine, "_run_due_monitors") as due, \
                patch("backend.research.asyncio.sleep", advance):
            await engine._loop(self.markets)
        self.assertEqual([run.startedAt for run in attempts], [ticks[0], ticks[1], ticks[3]])
        self.assertEqual([run.retryAttempt for run in attempts], [0, 1, 2])
        self.assertTrue(all(run.bootstrap for run in attempts))
        self.assertEqual(seed.call_count, 1)
        self.assertEqual(due.await_count, 5)
        self.assertEqual(engine.store.latest().id, attempts[-1].id)

    async def test_initial_backoff_survives_restarts_and_manual_publication_wins(self):
        first = self.make_engine(priced=True)
        self.addCleanup(first.store.close)
        run = first.store.claim("close", self.now, None, None, bootstrap=True)
        with self.assertRaisesRegex(ResearchConflict, "research_running"):
            first.store.claim("close", self.now, None, None, bootstrap=True)
        first.store.finish(run, self.now, status="failed", reason="research_failed")
        second = self.make_engine(priced=True)
        self.addCleanup(second.store.close)
        self.now += timedelta(seconds=29)
        with self.assertRaisesRegex(ResearchConflict, "initial_report_backoff"):
            second.store.claim("close", self.now, None, None, bootstrap=True)
        manual = await second.run("close", self.markets)
        self.now += timedelta(minutes=1)
        with self.assertRaisesRegex(ResearchConflict, "initial_report_exists"):
            first.store.claim("close", self.now, None, None, bootstrap=True)
        self.assertEqual(first.store.latest().id, manual.id)
        self.assertEqual(len(first.store.history(10)), 1)

    def test_intraday_schedule_anchors_to_the_open_without_crossing_short_sessions_or_dst(self):
        task = MonitorDraft(name="美股盘中", trigger="intraday", intervalMinutes=30)
        for start, expected in [
            ("2025-11-26T20:59:59Z", "2025-11-28T14:30:00Z"),  # Thanksgiving
            ("2025-11-28T14:29:30Z", "2025-11-28T14:30:00Z"),
            ("2025-11-28T14:30:00Z", "2025-11-28T15:00:00Z"),
            ("2025-11-28T15:05:49Z", "2025-11-28T15:30:00Z"),
            ("2025-11-28T17:30:00Z", "2025-12-01T14:30:00Z"),
            ("2025-11-28T18:00:00Z", "2025-12-01T14:30:00Z"),
            ("2026-03-06T20:59:00Z", "2026-03-09T13:30:00Z"),
            ("2026-10-30T19:45:00Z", "2026-11-02T14:30:00Z"),
        ]:
            with self.subTest(start=start):
                self.assertEqual(next_run(task, datetime.fromisoformat(start)), datetime.fromisoformat(expected))

    async def test_starting_late_skips_missed_market_windows_but_keeps_manual_runs(self):
        engine = self.make_engine()
        before = CLOSE.replace(hour=14, minute=0)
        task = engine.store.save_monitor(MonitorDraft(name="盘前", trigger="premarket", period="premarket"), before)
        self.now = before + timedelta(hours=1)
        await engine._run_due_monitors(self.markets)
        record, = engine.store.runs()
        self.assertEqual((record.status, record.reason), ("skipped", "outside_market_session"))
        engine.sources.collect.assert_not_called()
        self.assertIsNone(engine.store.latest())
        skipped = engine.store.monitor(task.id)
        self.assertEqual(skipped.nextRunAt, NEXT_CLOSE.replace(hour=14, minute=0))
        self.assertIsNone(skipped.nextRetryAt)
        self.assertIsNone(skipped.lastSuccessAt)
        report = await engine.run("premarket", self.markets, skipped)
        self.assertEqual((report.period, report.createdPhase), ("premarket", "intraday"))
        self.now = NEXT_CLOSE
        reopened = ResearchStore(self.database)
        for saved in (reopened.latest(), reopened.history(1)[0], reopened.report(report.id)):
            self.assertEqual((saved.period, saved.model_dump()["createdPhase"]), ("premarket", "intraday"))
        engine.sources.collect.assert_called_once()
        self.assertEqual(engine.store.monitor(task.id).nextRunAt, skipped.nextRunAt)

    async def test_report_time_reflects_the_actual_short_session_and_holiday(self):
        engine = self.make_engine()
        for when, expected in [
            ("2025-11-27T15:00:00Z", "close"),  # Thanksgiving
            ("2025-11-28T14:29:59Z", "premarket"),
            ("2025-11-28T14:30:00Z", "intraday"),
            ("2025-11-28T18:00:00Z", "close"),
            ("2026-03-09T13:30:00Z", "intraday"),
        ]:
            with self.subTest(when=when):
                self.now = datetime.fromisoformat(when)
                report = await engine.run("intraday", self.markets)
                self.assertEqual(report.model_dump()["createdPhase"], expected)
                self.assertEqual(engine.store.history(1)[0].createdPhase, expected)

    async def test_late_retry_will_not_create_an_after_hours_intraday_report(self):
        engine = self.make_engine()
        self.now = CLOSE.replace(hour=17, minute=59)
        task = engine.store.save_monitor(MonitorDraft(name="盘中跟踪", trigger="intraday", intervalMinutes=15), self.now)
        engine.sources.collect.side_effect = RuntimeError()
        await engine._run_due_monitors(self.markets)
        self.assertIsNotNone(engine.store.monitor(task.id).nextRetryAt)
        self.now += timedelta(minutes=5)
        await engine._run_due_monitors(self.markets)
        record = engine.store.runs()[0]
        self.assertEqual((record.status, record.reason, record.retryAttempt), ("skipped", "outside_market_session", 1))
        engine.sources.collect.assert_called_once()
        final = engine.store.monitor(task.id)
        self.assertIsNone(final.nextRetryAt)
        self.assertEqual(final.nextRunAt, NEXT_CLOSE.replace(hour=14, minute=30))

    def test_seeding_uses_regular_hours_but_does_not_overwrite_an_existing_all_day_schedule(self):
        engine = self.make_engine()
        engine.seed_monitors()
        original = engine.store.monitor("sys-intraday")
        self.assertEqual((original.trigger, original.nextRunAt), ("intraday", NEXT_CLOSE.replace(hour=14, minute=30)))
        custom = MonitorDraft(name="全天市场巡检", trigger="interval", intervalMinutes=90)
        changed = engine.store.save_monitor(custom, next_run(custom, self.now), original.id)
        engine.seed_monitors()
        self.assertEqual(engine.store.monitor(original.id), changed)

    async def test_disabling_during_a_batch_finishes_the_running_monitor_and_skips_the_next(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}))
        engine = self.make_engine()
        self.addCleanup(engine.store.close)

        def toggle(value):
            engine.save_integrations(IntegrationEdit(revision=engine.integration_settings().revision,
                                                     changes={"researchAuto": value}))

        toggle("1")
        self.assertTrue(engine.automatic)
        monitors = [Mock(id=key, period="intraday") for key in ("first", "next")]
        completed = []

        async def run(_period, _markets, monitor, *, scheduled):
            self.assertTrue(scheduled)
            if not completed:
                await asyncio.to_thread(toggle, "0")
            completed.append(monitor.id)

        with patch.object(engine.store, "monitors", return_value=monitors), patch.object(engine, "run", run):
            await engine._run_due_monitors(self.markets, background=True)
            self.assertFalse(engine.automatic)
            self.assertEqual(completed, ["first"])
            await engine._run_due_monitors(self.markets)
            self.assertEqual(completed, ["first", "first", "next"])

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

    async def test_probability_outages_retry_and_recovery_uses_last_qualified_book(self):
        def clock():
            return self.now

        class Source(DemoPolymarket):
            name = "polymarket"
            failure = None
            prices = Decimal("0.48"), Decimal("0.52")
            end = CLOSE + timedelta(hours=12)

            async def markets(self, condition_id=None):
                if self.failure == "metadata":
                    raise UpstreamUnavailable
                row, = await super().markets(condition_id)
                return [{**row, "endDate": self.end.isoformat()}]

            async def book(self, condition_id, asset_id):
                if self.failure == "book":
                    raise UpstreamUnavailable
                if self.failure == "timeout":
                    raise TimeoutError
                return Book(*self.prices, clock(), Decimal(10), Decimal(10))

        source = Source()
        markets = PredictionMarkets(source, now=clock, elapsed=lambda: clock().timestamp())
        self.enterContext(patch.dict("os.environ", {"RICHMAN_RESEARCH_NOTIFICATION_URLS": "json://127.0.0.1/research"}))
        self.enterContext(patch.object(logging.getLogger("apprise"), "disabled"))
        acknowledgment = Response()
        acknowledgment.status_code = 200
        acknowledgment._content = b"{}"
        sent = self.enterContext(patch("requests.sessions.Session.send", autospec=True, return_value=acknowledgment))
        engine = self.make_engine()
        monitor = engine.store.save_monitor(MonitorDraft(name="四小时盘口观察", trigger="probability", conditionId=DEMO_OPEN,
                                                         intervalMinutes=240, notify=True), self.now)
        mark_id = f"{DEMO_OPEN}:Yes"
        await engine._run_due_monitors(markets)
        run, = engine.store.runs()
        self.assertEqual((run.status, run.reason), ("skipped", "probability_baseline_initialized"))
        baseline = engine.store.probability_observation(monitor.id, mark_id)
        self.assertEqual(baseline.value, 50)

        self.now = CLOSE + timedelta(hours=4)
        for attempt, failure in enumerate(("metadata", "book", "timeout")):
            source.failure = failure
            await engine._run_due_monitors(markets)
            failed = engine.store.runs()[0]
            self.assertEqual((failed.status, failed.reason, failed.retryAttempt), ("failed", "probability_upstream_unavailable", attempt))
            state = engine.store.monitor(monitor.id)
            self.assertEqual((state.lastError, state.nextRetryAt, state.nextRunAt),
                             (failed.reason, self.now + timedelta(minutes=5), CLOSE + timedelta(hours=8)))
            self.assertEqual(engine.store.probability_observation(monitor.id, mark_id), baseline)
            self.assertEqual(engine.store.history(10), [])
            self.now = state.nextRetryAt
            engine.store.close()
            engine = self.make_engine()

        source.failure = None
        source.prices = Decimal("0.56"), Decimal("0.60")
        await engine._run_due_monitors(markets)
        report = engine.store.latest(task_id=monitor.id)
        self.assertIsNotNone(report)
        signal, = (item for item in report.signals if item.kind == "probability")
        self.assertEqual(signal.evidenceIds[1], baseline.evidenceId)
        change, = report.changes
        self.assertEqual((change.previousValue, change.delta, change.unit), (50, 8, "pp"))
        completed = engine.store.runs()[0]
        self.assertEqual((completed.status, completed.retryAttempt), ("completed", 3))
        state = engine.store.monitor(monitor.id)
        self.assertEqual((state.lastSuccessAt, state.lastError, state.nextRetryAt), (self.now, None, None))
        delivery, = completed.deliveries
        self.assertEqual((delivery.signalId, delivery.status), (signal.id, "pending"))
        await engine.deliver_notifications()
        await engine.deliver_notifications()
        sent.assert_called_once()
        body = json.loads(sent.call_args.args[1].body)["message"]
        self.assertIn("+8.00 个百分点", body)
        self.assertIn(f"/history/{report.id}", body)
        delivery, = engine.store.runs()[0].deliveries
        self.assertEqual((delivery.status, delivery.attempts), ("sent", 1))

        self.now = CLOSE + timedelta(hours=8)
        source.failure = "metadata"
        await engine._run_due_monitors(markets)
        waiting = engine.store.monitor(monitor.id)
        self.assertEqual(waiting.nextRetryAt, self.now + timedelta(minutes=5))
        self.now = waiting.nextRetryAt
        source.failure = None
        source.prices = Decimal("0.6399"), Decimal("0.6800")
        await engine._run_due_monitors(markets)
        below = engine.store.runs()[0]
        state = engine.store.monitor(monitor.id)
        self.assertEqual((below.status, below.reason, below.retryAttempt, below.deliveries),
                         ("skipped", "probability_below_threshold", 1, []))
        self.assertEqual((state.lastError, state.nextRetryAt), (None, None))
        self.assertAlmostEqual(engine.store.probability_observation(monitor.id, mark_id).value, 65.995)
        await engine.deliver_notifications()
        sent.assert_called_once()

        self.now = source.end
        await engine._run_due_monitors(markets)
        closed = engine.store.runs()[0]
        self.assertEqual((closed.status, closed.reason), ("skipped", "probability_market_closed"))
        self.assertIsNone(engine.store.monitor(monitor.id).nextRetryAt)
        self.assertEqual([item.id for item in engine.store.history(10)], [report.id])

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

    async def test_disclosure_notifications_keep_first_body_after_source_revision(self):
        self.now = datetime(2026, 12, 2, 13, tzinfo=UTC)
        published_at = self.now + timedelta(minutes=10)
        filing_date = date(2026, 11, 27)
        filing_title = "Micron Technology, Inc. 2026-11-27 10-Q"
        topic = "存储行业供需"
        hypothesis = "美光 GAAP 毛利率同比上升"
        base_url = "https://richman.example.test"
        primary, secondary = "primary.example.test", "secondary.example.test"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_RESEARCH_NOTIFICATION_URLS": f"json://{primary} json://{secondary}",
            "RICHMAN_RESEARCH_APP_URL": base_url,
        }))
        self.enterContext(patch.object(logging.getLogger("apprise"), "disabled"))
        instrument, = (item for item in US_EQUITY_INSTRUMENTS if item.id == MU)
        gross = 740
        reject_secondary = True
        calls = []

        def collect(_now):
            metrics = filing_financials(quarter_html(gross).encode(), QUARTER_URL, filing_date, annual=False)
            return SourceBatch(documents=[SourceDocument(
                id=QUARTER, title=filing_title, publisher="SEC EDGAR", url=QUARTER_URL, publishedAt=published_at,
                source=f"sec:{CIK}", kind="official", instruments=[MU],
                material=ResearchMaterial(accession=QUARTER, form="10-Q", reportDate=filing_date, financials=metrics),
            )])

        def create_engine():
            return ResearchEngine(ResearchStore(self.database), {MU: instrument}, lambda _: None,
                                  sources=Mock(collect=collect), clock=lambda: self.now)

        def respond(_session, request, **_options):
            host = urlsplit(request.url).hostname
            calls.append((host, json.loads(request.body)["message"]))
            response = Response()
            response.status_code = 503 if host == secondary and reject_secondary else 200
            response._content = b"{}"
            return response

        with patch("requests.sessions.Session.send", autospec=True, side_effect=respond):
            engine = create_engine()
            thesis = engine.store.save_thesis(ThesisDraft(title=topic, instruments=[MU], hypotheses=[ThesisHypothesis(
                text=hypothesis, invalidation=["美光 GAAP 毛利率同比下降"],
            )]), self.now)
            draft = MonitorDraft(name="美光披露监控", period="intraday", trigger="interval", intervalMinutes=15,
                                 instruments=[MU], thesisId=thesis.id, notify=True)
            monitor = engine.store.save_monitor(draft, next_run(draft, self.now))
            self.now = monitor.nextRunAt
            await engine._run_due_monitors(self.markets)
            original = engine.store.latest(task_id=monitor.id)
            await engine.deliver_notifications()
            initial_bodies = [body for channel, body in calls if channel == primary]
            self.assertCountEqual([body.splitlines()[0] for body in initial_bodies], [
                f"Richman · {filing_title}", f"Richman · {topic} 有待核对的新证据",
            ])
            self.assertCountEqual(calls, [(channel, body) for channel in (primary, secondary) for body in initial_bodies])
            for body in initial_bodies:
                for text in (f"标的 · {MU}", "GAAP 毛利率同比下降（本期 37.00%，对照 40.00%）",
                             f"受影响的假设 · 「{hypothesis}」的挑战线索", f"相关主题 · {topic}",
                             f"报告 · {base_url}/history/{original.id}"):
                    self.assertIn(text, body)
            primary_id, secondary_id = engine.notification_channels
            initial_runs = engine.store.runs()
            self.assertCountEqual([(d.channelId, d.status, d.attempts) for d in initial_runs[0].deliveries],
                                  [(primary_id, "sent", 1), (secondary_id, "retry", 1)] * 2)
            engine.store.close()

            gross = 960
            reject_secondary = False
            self.now += timedelta(minutes=15)
            restarted = create_engine()
            await restarted._run_due_monitors(self.markets)
            revised = restarted.store.latest(task_id=monitor.id)
            self.assertNotEqual(revised.id, original.id)
            self.assertEqual(restarted.store.report(original.id), original)
            review, = revised.theses[0].hypothesisReviews
            new_ref, = review.supportEvidenceIds
            updated, = restarted.store.evidence([new_ref], report_id=revised.id)
            margin = next(metric for metric in updated.material.financials if metric.label == "GAAP 毛利率")
            self.assertEqual((margin.value, margin.previousValue), (48, 40))

            await restarted.deliver_notifications()
            retried = [(channel, body) for channel, body in calls[4:] if body.endswith(f"/history/{original.id}")]
            self.assertCountEqual(retried, [(secondary, body) for body in initial_bodies])
            revised_calls = [(channel, body) for channel, body in calls[4:] if body.endswith(f"/history/{revised.id}")]
            revised_bodies = [body for channel, body in revised_calls if channel == primary]
            self.assertEqual(len(revised_bodies), 2)
            self.assertCountEqual(revised_calls, [(channel, body) for channel in (primary, secondary) for body in revised_bodies])
            for body in revised_bodies:
                self.assertIn("GAAP 毛利率同比上升（本期 48.00%，对照 40.00%）", body)
                self.assertIn(f"受影响的假设 · 「{hypothesis}」的支持线索", body)
            self.assertEqual(len(calls), 10)
            revised_run, original_run = restarted.store.runs()
            self.assertEqual((revised_run.id, original_run.id), (revised.id, original.id))
            self.assertCountEqual([(d.channelId, d.status, d.attempts) for d in original_run.deliveries],
                                  [(primary_id, "sent", 1), (secondary_id, "sent", 2)] * 2)
