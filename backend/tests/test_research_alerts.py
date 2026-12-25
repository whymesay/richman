import asyncio
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.polymarket import PredictionDetail, PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, DEMO_SETTLED, DemoPolymarket
from backend.research_earnings_archive import EarningsCalendar, EarningsCalendarRow, EarningsSourceCheck
from backend.research_sources import MacroPoint, SourceBatch, _series
from backend.research_store import ResearchStore
from backend.research_market_push import deliver_pending
from backend.research_push import PushDelivery


ROOT = "/api/v1/research"
ALERTS = f"{ROOT}/alerts"
AAPL, MU = "XNAS:AAPL", "XNAS:MU"


class AlertLifecycleTest(IsolatedAsyncioTestCase):
    async def test_shutdown_joins_an_in_progress_earnings_check(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        engine = create_app(research_automatic=True).state.research
        started, release, finished = asyncio.Event(), Event(), Event()
        loop = asyncio.get_running_loop()

        def check():
            loop.call_soon_threadsafe(started.set)
            if release.wait(3):
                finished.set()

        with patch.object(engine, "refresh_earnings_calendar", side_effect=check):
            task = asyncio.create_task(engine._earnings_loop())
            try:
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
            finally:
                release.set()
                if not task.cancelling():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(task.cancelled())
            self.assertTrue(finished.is_set())


class AlertTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_RESEARCH_INSTRUMENTS": AAPL,
        }, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3"
        self.now = datetime(2026, 12, 1, 14, tzinfo=UTC)
        self.provider = DemoUsEquityProvider()

    def client(self):
        app = self.app = create_app(self.provider, research_store=ResearchStore(self.path))
        self.engine = app.state.research
        self.engine.now = lambda: self.now
        markets = PredictionMarkets(DemoPolymarket(), now=self.engine.now, elapsed=lambda: self.now.timestamp())
        client = self.enterContext(TestClient(app))
        app.state.prediction_markets = markets
        return client

    def add(self, client, kind, **fields):
        response = client.post(ALERTS, json={"name": kind, "kind": kind, **fields})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def run_report(self, client):
        response = client.post(f"{ROOT}/run", json={"period": "intraday"})
        self.assertEqual(response.status_code, 201)
        return response.json()

    def state(self, client):
        return client.get(ALERTS).raise_for_status().json()

    def test_consensus_counts_distinct_live_buyers_per_outcome_and_pushes_once(self):
        from backend.polymarket_activity import TradeSample, demo_wallet, fixture
        from backend.polymarket_archive import archive

        client = self.client()
        draft = dict(kind="wallet_consensus", name="共识", windowMinutes=5, threshold=500, minWallets=2)
        self.assertEqual(client.post(ALERTS, json=draft).json()["detail"], "consensus_requires_live")
        self.engine.active_prediction_order = ("polymarket",)
        self.enterContext(patch.object(self.app.state.prediction_markets.source, "name", "polymarket"))
        for bad in (dict(minWallets=1), dict(threshold=-10), dict(windowMinutes=10), dict(side="BUY")):
            self.assertEqual(client.post(ALERTS, json=draft | bad).status_code, 422)
        base = "/api/v1/prediction-markets"
        for i in range(2):
            client.put(base + "/wallets/" + demo_wallet(i), json={"name": f"鲸鱼{i}"}).raise_for_status()
        rule = client.post(ALERTS, json=draft).raise_for_status().json()
        path = ALERTS + "/" + rule["id"]
        push = dict(endpoint="https://fcm.googleapis.com/fcm/send/consensus", keys=dict(auth="b" * 16, p256dh="a" * 32))
        client.put(ALERTS + "/market-push", json=push).raise_for_status()
        self.now += timedelta(minutes=2)
        buy = fixture(self.now, None, 0, None).trades[0]
        other = buy.model_copy(update={"wallet": demo_wallet(1), "id": "other"})
        rows = [buy, buy, buy.model_copy(update={"id": "repeat"}),
                other.model_copy(update={"id": "opposite", "outcomeIndex": 1, "outcome": "No"}),
                other.model_copy(update={"id": "sale", "side": "SELL"}),
                other.model_copy(update={"id": "small", "amount": 499}),
                other.model_copy(update={"id": "old", "tradedAt": self.now - timedelta(minutes=3)})]

        async def read(source, now, condition, minimum, wallet, cursor):
            return TradeSample(source="polymarket", asOf=now, hasMore=False,
                               trades=[row for row in rows if row.wallet == wallet])

        self.enterContext(patch("backend.polymarket_consensus.read_sample", read))
        self.enterContext(patch("backend.research_trade_alerts.read_sample", read))

        def check():
            return client.post(ALERTS + "/check-markets").raise_for_status().json()["triggered"]

        archive(self.engine.store, TradeSample(source="polymarket", asOf=self.now, hasMore=False, trades=[other]))
        self.assertEqual(check(), 0)
        self.assertEqual(client.get(base + "/consensus?minimum=500").json()["signals"], [])
        rows.append(other)
        self.assertEqual(check(), 1)
        self.assertEqual(check(), 0)
        signal = client.get(base + "/consensus?minimum=500").json()["signals"][0]
        self.assertEqual(len(signal["buyers"]), 2)
        self.assertEqual(signal["amount"], 3 * buy.amount)
        self.assertEqual(self.state(client)["history"][0]["conditionId"], DEMO_OPEN)
        with patch.object(self.engine.web_push, "deliver", return_value=PushDelivery("a", True)) as send:
            deliver_pending(self.engine)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[1]["kind"], "wallet_consensus")
            self.assertIn("2 个钱包", send.call_args.args[1]["body"])
        self.now += timedelta(minutes=6)
        self.assertEqual(check(), 0)
        rows.extend([row.model_copy(update={"id": row.id + "2", "tradedAt": self.now}) for row in (buy, other)])
        self.assertEqual(check(), 1)
        client.patch(path, json={"enabled": False}).raise_for_status()
        self.now += timedelta(seconds=5)
        client.patch(path, json={"enabled": True}).raise_for_status()
        self.assertEqual(check(), 0)
        client.delete(base + "/wallets/" + demo_wallet(1)).raise_for_status()
        self.assertEqual(client.get(base + "/consensus").json()["signals"], [])

    def test_watched_wallet_background_resumes_backfill_and_reopens_archive(self):
        from backend.polymarket_activity import TradeSample, fixture
        from backend.polymarket_archive import history

        client = self.client()
        self.enterContext(patch.object(self.app.state.prediction_markets.source, "name", "polymarket"))
        base = "/api/v1/prediction-markets"
        fill = fixture(self.now, None, 0, None).trades[0]
        address = base + "/wallets/" + fill.wallet
        client.put(address, json={"name": "观察"}).raise_for_status()
        cursors = []

        async def read(source, now, condition, minimum, wallet, cursor):
            self.assertEqual((wallet, minimum), (fill.wallet, 0))
            cursors.append(cursor)
            if cursor == "5" and cursors.count("5") == 1:
                raise TimeoutError
            index = int(cursor or 0)
            row = fill.model_copy(update={"id": str(index), "tradedAt": fill.tradedAt - timedelta(hours=index)})
            return TradeSample(source="polymarket", asOf=now, trades=[row],
                               nextCursor=str(index + 1) if index < 11 else None, hasMore=index < 11)

        self.enterContext(patch("backend.research_trade_alerts.read_sample", read))
        for _ in range(2):
            # Replace the in-memory worker as on restart. The SQLite checkpoint must survive.
            self.engine.trade_alerts = type(self.engine.trade_alerts)(self.engine)
            client.post(ALERTS + "/check-markets").raise_for_status()
            self.now += timedelta(seconds=31)
        self.assertEqual(cursors[-2:], ["10", "11"])
        self.assertEqual(cursors.count("5"), 2)
        self.assertEqual(cursors.count("4"), 1)
        self.assertEqual(len(self.state(client)["history"]), 0)
        client.delete(address).raise_for_status()
        calls = len(cursors)
        client.post(ALERTS + "/check-markets").raise_for_status()
        self.assertEqual(len(cursors), calls)
        archive = ResearchStore(self.path)
        self.addCleanup(archive.close)
        result = history(archive, "polymarket", self.now, 1440, 0, None, fill.wallet, None)
        self.assertEqual(sum(row.count for row in result.buckets), 12)
        self.assertEqual(result.buckets[-1].cumulative, 12 * fill.amount)

    def test_large_trades_cross_pages_fire_per_fill_and_never_replay_on_resume(self):
        from backend.polymarket_activity import TradeSample, fixture

        client = self.client()
        draft = dict(kind="large_trade", name="鲸鱼", wallet="0x" + "A" * 40, threshold=1000, side="BUY")
        self.assertEqual(client.post(ALERTS, json=draft).json()["detail"], "large_trade_requires_live")
        self.engine.active_prediction_order = ("polymarket",)
        for bad in ({"wallet": "0x123"}, {"side": "BOTH"}, {"threshold": 9}, {"threshold": 101.1}, {"outcome": "No"}):
            self.assertEqual(client.post(ALERTS, json=draft | bad).status_code, 422)
        rule = client.post(ALERTS, json=draft).raise_for_status().json()
        path = ALERTS + "/" + rule["id"]
        push = dict(endpoint="https://fcm.googleapis.com/fcm/send/example", keys=dict(auth="b" * 16, p256dh="a" * 32))
        client.put(ALERTS + "/market-push", json=push).raise_for_status()
        self.now += timedelta(seconds=90)
        fill = fixture(self.now, None, 0, None).trades[0]
        second = fill.model_copy(update={"id": "second"})
        first = [fill, fill.model_copy(update={"id": "sell", "side": "SELL"}),
                 fill.model_copy(update={"id": "small", "amount": 999}),
                 fill.model_copy(update={"id": "old", "tradedAt": self.now - timedelta(minutes=2)})]
        calls = []

        async def read(source, now, condition, minimum, wallet, cursor):
            calls.append((minimum, wallet, cursor))
            return TradeSample(source="polymarket", asOf=now, trades=[fill, second] if cursor else first,
                               nextCursor=None if cursor else "more", hasMore=not cursor)

        self.enterContext(patch("backend.research_trade_alerts.read_sample", read))
        self.enterContext(patch.object(self.app.state.prediction_markets.source, "name", "polymarket"))

        def check():
            return client.post(ALERTS + "/check-markets").raise_for_status().json()["triggered"]

        self.assertEqual(check(), 2)
        self.assertEqual(calls, [(1000, fill.wallet, None), (1000, fill.wallet, "more")])
        self.assertEqual(check(), 0)
        self.assertEqual(len(self.state(client)["history"]), 2)
        with patch.object(self.engine.web_push, "deliver", return_value=PushDelivery("a", True)) as send:
            deliver_pending(self.engine)
            self.assertEqual(send.call_count, 2)
            notification = send.call_args.args[1]
            self.assertEqual(notification["kind"], "large_trade")
            self.assertEqual(notification["url"], "/prediction-markets/" + DEMO_OPEN)
            self.assertIn("18,800.00", notification["body"])
        client.patch(path, json={"enabled": False}).raise_for_status()
        first.append(fill.model_copy(update={"id": "paused", "tradedAt": self.now}))
        self.now += timedelta(minutes=1)
        client.patch(path, json={"enabled": True}).raise_for_status()
        self.assertEqual(check(), 0)
        self.now += timedelta(seconds=30)
        first.append(fill.model_copy(update={"id": "new", "tradedAt": self.now}))
        self.assertEqual(check(), 1)
        self.run_report(client)
        self.assertEqual(len(self.state(client)["history"]), 3)

    def test_market_move_uses_fresh_samples_deduplicates_and_resets_after_pause(self):
        client = self.client()
        detail = PredictionDetail.model_validate(client.get("/api/v1/prediction-markets/" + DEMO_OPEN).json())
        detail.marketEndUtc = self.now + timedelta(hours=1)
        detail.source = "polymarket"
        quote = detail.outcomes[0]
        quote.method, quote.spread = "midpoint", .02
        quote.bidSize = quote.askSize = 5
        quote.bookAt = quote.asOf = self.now
        quote.price = quote.impliedProbability = .40

        async def read(condition, outcome):
            self.assertEqual((condition, outcome), (DEMO_OPEN, "Yes"))
            return detail

        self.enterContext(patch.object(self.app.state.prediction_markets, "probability_detail", read))
        args = dict(conditionId=DEMO_OPEN, outcome="Yes", threshold=.05, windowMinutes=5)
        rule = self.add(client, "probability_move", **args)
        self.assertIn("基准 40.00%", rule["lastObservation"])
        path = ALERTS + "/" + rule["id"]

        def check(price, minutes=1):
            self.now += timedelta(minutes=minutes)
            quote.bookAt = quote.asOf = self.now
            quote.impliedProbability = quote.price = price
            return client.post(ALERTS + "/check-markets", headers={"X-Richman-Action": "research"}).raise_for_status().json()

        self.assertEqual(check(.45)["triggered"], 1)
        self.assertEqual(check(.46, 0)["unchanged"], 1)
        quote.bidSize = None
        self.assertEqual(check(.40)["unavailable"], 1)
        quote.bidSize = 1
        self.assertEqual(check(.47)["triggered"], 0)
        self.assertEqual(check(.34)["triggered"], 1)
        self.assertIn("-6.00", self.state(client)["history"][0]["observation"])
        self.assertEqual(check(.60, 6)["triggered"], 0)
        self.assertEqual(check(.61)["triggered"], 0)
        client.patch(path, json={"enabled": False}).raise_for_status()
        self.assertEqual(check(.8)["checked"], 0)
        client.patch(path, json={"enabled": True}).raise_for_status()
        self.assertEqual(check(.9)["triggered"], 0)
        self.assertEqual(check(.8)["triggered"], 1)
        detail.tradingStatus = "closed"
        self.assertEqual(check(.35)["closed"], 1)
        self.assertFalse(self.state(client)["rules"][0]["enabled"])
        self.assertEqual(len(self.state(client)["history"]), 3)
        self.assertEqual(self.state(client)["history"][0]["conditionId"], DEMO_OPEN)

    def test_market_move_scheduler_restores_baseline_without_report_or_page(self):
        client = self.client()
        detail = PredictionDetail.model_validate(client.get("/api/v1/prediction-markets/" + DEMO_OPEN).json())
        detail.marketEndUtc = self.now + timedelta(hours=1)
        detail.source = "polymarket"
        quote = detail.outcomes[1]
        quote.method, quote.spread = "midpoint", .02
        quote.bidSize = quote.askSize = 5
        quote.bookAt = quote.asOf = self.now
        quote.price = quote.impliedProbability = .75
        with patch.object(self.app.state.prediction_markets, "probability_detail", return_value=detail):
            for comparison in ("gte", "lte"):
                self.add(client, "probability_move", conditionId=DEMO_OPEN, comparison=comparison,
                         outcome=quote.label, threshold=.05, windowMinutes=15)
        client.close()
        self.now += timedelta(minutes=1)
        quote.bookAt = quote.asOf = self.now
        quote.price = quote.impliedProbability = .68

        app = create_app(self.provider, research_store=ResearchStore(self.path), research_automatic=False)
        app.state.research.now = lambda: self.now
        worker = app.state.research.market_alerts
        check = worker.check
        done = Event()

        async def checked(markets):
            result = await check(markets)
            done.set()
            return result

        with (patch.dict("os.environ", {"RICHMAN_PREDICTION_VENDORS": "polymarket"}),
              patch.object(PredictionMarkets, "probability_detail", return_value=detail) as fetch,
              patch.object(worker, "check", checked), TestClient(app) as restarted):
            self.assertTrue(done.wait(3))
            fetch.assert_awaited_once_with(DEMO_OPEN, quote.label)
            hits = self.state(restarted)["history"]
            self.assertEqual(len(hits), 1)
            self.assertIn("下跌", hits[0]["conditionLabel"])
            self.assertIn("-7.00", hits[0]["observation"])

    def test_market_push_is_opt_in_per_device_retries_and_does_not_share_autopilot(self):
        client = self.client()
        path = ALERTS + "/market-push"
        first = dict(endpoint="https://fcm.googleapis.com/fcm/send/testing", keys=dict(auth="b" * 16, p256dh="a" * 32))
        second = first | {"endpoint": "https://web.push.apple.com/other"}
        self.assertFalse(client.get(path).json()["enabled"])
        self.engine.active_prediction_order = ("polymarket",)
        self.assertTrue(client.get(path).json()["enabled"])
        self.assertEqual(client.put(path, json=first | {"endpoint": "http://localhost/test"}).status_code, 422)
        self.assertFalse(client.post(path + "/status", json=first).json()["registered"])
        client.put(ROOT + "/autopilot/push/subscription", json=second).raise_for_status()
        self.assertFalse(client.post(path + "/status", json=second).json()["registered"])
        self.assertTrue(client.put(path, json=first).raise_for_status().json()["registered"])
        self.assertEqual(self.engine.web_push.count(), 1)
        detail = PredictionDetail.model_validate(client.get("/api/v1/prediction-markets/" + DEMO_OPEN).json())
        detail.marketEndUtc = self.now + timedelta(hours=1)
        detail.source = "polymarket"
        quote = detail.outcomes[0]
        quote.method, quote.spread, quote.bidSize, quote.askSize = "midpoint", .02, 5, 5
        quote.bookAt = quote.asOf = self.now
        quote.price = quote.impliedProbability = .40
        with patch.object(self.app.state.prediction_markets, "probability_detail", return_value=detail):
            self.add(client, "probability_move", conditionId=DEMO_OPEN, outcome="Yes", threshold=.05, windowMinutes=5)
            self.now += timedelta(minutes=1)
            quote.bookAt = quote.asOf = self.now
            quote.price = quote.impliedProbability = .50
            self.assertEqual(client.post(ALERTS + "/check-markets").raise_for_status().json()["triggered"], 1)
        client.put(path, json=second).raise_for_status()
        with patch.object(self.engine.web_push, "deliver", side_effect=[
            PushDelivery("a", False), PushDelivery("a", True), PushDelivery("b", False, gone=True),
        ]) as send:
            deliver_pending(self.engine)
            self.assertTrue(client.post(path + "/status", json=first).json()["failed"])
            self.assertEqual(send.call_args.args[0]["endpoint"], first["endpoint"])
            self.assertEqual(send.call_args.args[1]["url"], "/prediction-markets/" + DEMO_OPEN)
            self.assertIn("+10.00", send.call_args.args[1]["body"])
            deliver_pending(self.engine)
            self.assertEqual(send.call_count, 1)
            self.now += timedelta(seconds=60)
            deliver_pending(self.engine)
            deliver_pending(self.engine)
            self.assertEqual(send.call_count, 2)
            self.assertFalse(client.post(path + "/status", json=first).json()["failed"])
            self.assertTrue(client.request("DELETE", ROOT + "/autopilot/push/subscription", json=second).json()["keepSubscription"])
            self.assertEqual(client.post(path + "/test", json=second).json()["removed"], 1)
            self.assertFalse(client.post(path + "/status", json=second).json()["registered"])
            self.assertFalse(client.request("DELETE", path, json=first).json()["registered"])
            self.assertEqual(client.post(path + "/test", json=first).status_code, 409)

    def test_market_move_rejects_invalid_parameters_and_demo(self):
        client = self.client()
        draft = dict(kind="probability_move", name="异动", conditionId=DEMO_OPEN, outcome="Yes", threshold=.05, windowMinutes=5)
        for change in ({"threshold": 0}, {"threshold": 5}, {"windowMinutes": None}, {"windowMinutes": 7}):
            self.assertEqual(client.post(ALERTS, json=draft | change).status_code, 422)
        self.assertEqual(client.post(ALERTS, json=draft).json()["detail"], "market_move_requires_live")

    def test_all_five_kinds_use_archived_evidence_and_survive_restart(self):
        client = self.client()
        self.add(client, "price", instrumentId=MU, comparison="gte", threshold=1)
        self.add(client, "volume", instrumentId=MU, comparison="lte", threshold=10)
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=0.47)
        self.add(client, "macro", seriesId="DGS10", comparison="gte", threshold=3)
        self.add(client, "earnings", instrumentId=AAPL, daysBefore=9)
        yesterday = self.now.date() - timedelta(days=1)
        batch = SourceBatch(macro=[_series("DGS10", [MacroPoint(date=yesterday, value=3.1, vintageDate=yesterday)])])
        self.engine.sources = Mock(collect=Mock(return_value=batch))
        first = self.run_report(client)
        self.assertIn(MU, {mark["id"] for mark in first["marks"]})
        self.run_report(client)
        hits = self.state(client)["history"]
        self.assertCountEqual([hit["kind"] for hit in hits], ["price", "volume", "earnings", "macro", "probability"])
        for hit in hits:
            if hit["kind"] == "earnings":
                self.assertEqual(hit["earningsDate"], "2026-12-10")
                self.assertIsNone(hit["reportId"])
            else:
                self.assertEqual(hit["reportId"], first["id"])
                self.assertIn(hit["evidenceId"], {item["id"] for item in first["evidence"]})
        self.assertEqual({item["source"] for item in hits}, {"demo", "fred:DGS10"})
        self.assertTrue(all(not row.deliveries for row in self.engine.store.runs()))
        reopened = self.client()
        self.assertEqual(self.state(reopened)["history"], hits)

    def test_stale_and_paused_observations_cannot_fire_or_rearm(self):
        client = self.client()
        rule = self.add(client, "price", instrumentId=AAPL, comparison="gte", threshold=100)
        url = f"{ALERTS}/{rule['id']}"
        snapshot = self.engine.overview(AAPL)
        def observe(value, status):
            self.now += timedelta(minutes=1)
            bar = snapshot.bars[-1].model_copy(update={"close": value})
            self.engine.overview = Mock(return_value=snapshot.model_copy(update={
                "marketMeta": snapshot.marketMeta.model_copy(update={"status": status}), "bars": [*snapshot.bars[:-1], bar],
            }))
            self.run_report(client)

        observe(120, "stale")
        self.assertEqual(self.state(client)["rules"][0]["lastStatus"], "stale")
        self.assertEqual(self.state(client)["history"], [])
        observe(120, "fresh")
        observe(90, "stale")
        observe(130, "fresh")
        self.assertEqual(len(self.state(client)["history"]), 1)
        client.patch(url, json={"enabled": False}).raise_for_status()
        observe(90, "fresh")
        client.patch(url, json={"enabled": True}).raise_for_status()
        observe(120, "fresh")
        self.assertEqual(len(self.state(client)["history"]), 1)
        observe(90, "fresh")
        observe(120, "fresh")
        self.assertEqual(len(self.state(client)["history"]), 2)
        client.delete(url).raise_for_status()
        self.assertEqual(self.state(client)["rules"], [])
        self.assertEqual(len(self.state(client)["history"]), 2)
        self.assertEqual(client.patch(url, json={"enabled": True}).json()["detail"], "alert_not_found")

    def test_report_quote_cannot_trigger_at_or_after_market_deadline(self):
        self.now = datetime(2026, 12, 1, 21, 55, tzinfo=UTC)
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)
        for minute in (0, 2):
            self.now = datetime(2026, 12, 1, 22, minute, tzinfo=UTC)
            report = self.run_report(client)
            quote = next(item for item in report["evidence"] if item["kind"] == "probability")
            self.assertEqual(quote["polymarket"]["marketEndUtc"], "2026-12-01T22:00:00Z")
            state = self.state(client)
            self.assertEqual(state["history"], [])
            self.assertEqual(state["rules"][0]["lastStatus"], "unavailable")

    def test_deadline_rechecked_after_report_collection(self):
        self.now = datetime(2026, 12, 1, 21, 59, 50, tzinfo=UTC)
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)

        def collect(_):
            self.now += timedelta(seconds=10)
            return SourceBatch()

        self.engine.sources = Mock(collect=collect)
        self.run_report(client)
        self.assertEqual(self.state(client)["history"], [])

    def test_deadline_rechecked_after_evaluating_predictions(self):
        self.now = datetime(2026, 12, 1, 21, 59, 50, tzinfo=UTC)
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)

        def evaluate(*_):
            self.now += timedelta(seconds=11)
            return []

        with patch.object(self.engine, "_evaluate", side_effect=evaluate):
            report = self.run_report(client)
        self.assertEqual(report["createdAt"], "2026-12-01T21:59:50Z")
        self.assertEqual(self.state(client)["history"], [])

    def test_earnings_check_failure_cannot_fail_an_already_committed_report(self):
        client = self.client()
        self.add(client, "earnings", instrumentId=AAPL, daysBefore=10)
        with patch.object(self.engine.earnings, "calendar", side_effect=sqlite3.OperationalError("synthetic lock")):
            with self.assertLogs("uvicorn.error.richman.research", level="WARNING") as log:
                report = self.run_report(client)
        self.assertIn(report["id"], log.output[0])
        self.assertNotIn("synthetic lock", str(log.output))
        run, = self.engine.store.runs()
        self.assertEqual((run.id, run.status), (report["id"], "completed"))
        self.assertEqual(self.engine.store.report(run.id).model_dump(mode="json"), report)
        self.assertEqual(self.state(client)["history"], [])
        client.post(f"{ROOT}/earnings/refresh").raise_for_status()
        self.assertEqual(len(self.state(client)["history"]), 1)

    def test_closed_market_is_not_replaced_with_a_last_trade_or_a_different_outcome(self):
        client = self.client()
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="Yes", comparison="gte", threshold=.4)
        self.add(client, "probability", conditionId=DEMO_OPEN, outcome="No", comparison="gte", threshold=.4)

        class Closed(DemoPolymarket):
            async def markets(self, condition_id=None):
                return [dict(item, closed=True) for item in await super().markets(condition_id)]

        self.app.state.prediction_markets = PredictionMarkets(Closed(), now=self.engine.now)
        self.run_report(client)
        self.assertEqual(self.state(client)["history"], [])
        self.engine.condition = DEMO_SETTLED
        self.app.state.prediction_markets = PredictionMarkets(DemoPolymarket(), now=self.engine.now)
        report = self.run_report(client)
        hit, = self.state(client)["history"]
        self.assertIn("Yes", hit["conditionLabel"])
        self.assertIn(hit["evidenceId"], {row["id"] for row in report["evidence"]})

    def test_refresh_checks_confirmed_upcoming_earnings_only(self):
        client = self.client()
        self.add(client, "earnings", instrumentId=MU, daysBefore=1)
        self.assertIn(MU, {item.id for item in self.engine._earnings_instruments()})
        row = EarningsCalendarRow(id="example", instrumentId=MU, symbol="MU", date=date(2026, 12, 2),
                                  source="issuer", confirmed=True, actualAvailableAt=None, estimate=None, estimateHistory=[])
        check = EarningsSourceCheck(source="issuer", status="ok", checkedAt=self.now)
        def refresh(item, source=check):
            calendar = EarningsCalendar(status=source.status, checkedAt=source.checkedAt, rows=[item], sources=[source])
            with patch.object(self.engine.earnings, "calendar", return_value=calendar):
                client.post(f"{ROOT}/earnings/refresh").raise_for_status()
        refresh(row.model_copy(update={"confirmed": False}))
        refresh(row.model_copy(update={"date": date(2026, 11, 30)}))
        refresh(row.model_copy(update={"vendorUpdatedAt": self.now + timedelta(minutes=1)}))
        refresh(row, check.model_copy(update={"checkedAt": self.now - timedelta(days=2)}))
        self.assertEqual(self.state(client)["history"], [])
        refresh(row)
        refresh(row)
        hit, = self.state(client)["history"]
        self.assertEqual((hit["kind"], hit["earningsDate"]), ("earnings", "2026-12-02"))

    def test_unknown_market_and_invalid_conditions_are_rejected(self):
        client = self.client()
        for payload, code in [
            ({"kind": "price", "instrumentId": MU, "comparison": "lte"}, 422),
            ({"kind": "price", "instrumentId": "XNAS:UNKNOWN", "comparison": "gte", "threshold": 1}, 404),
            ({"kind": "volume", "instrumentId": MU, "comparison": "gte", "threshold": 0}, 422),
            ({"kind": "macro", "seriesId": "UNKNOWN", "comparison": "gte", "threshold": 1}, 422),
            ({"kind": "earnings", "instrumentId": MU, "daysBefore": 31}, 422),
            ({"kind": "earnings", "instrumentId": MU, "threshold": 1, "daysBefore": 1}, 422),
            ({"kind": "probability", "conditionId": DEMO_OPEN, "outcome": "Yes", "comparison": "gte", "threshold": 47}, 422),
            ({"kind": "probability", "conditionId": DEMO_SETTLED, "outcome": "No", "comparison": "lte", "threshold": .5}, 409),
        ]:
            with self.subTest(payload=payload):
                self.assertEqual(client.post(ALERTS, json={"name": "example", **payload}).status_code, code)
        self.assertEqual(self.state(client)["rules"], [])
