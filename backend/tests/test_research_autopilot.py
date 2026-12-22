from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.exchange_rates import FxPoint, FxReference
from backend.research_autopilot import _actions, _checkpoints, _portfolio, _preferences, dashboard_for
from backend.research_metrics import PortfolioPosition, analyze_portfolio
from backend.research_positions import OperationPage, PositionLedger
from backend.research_push import PushDelivery, _deliver_autopilot_changes
from backend.research_models import MarketMark, ThesisDraft, ThesisHypothesis
from backend.research_store import ResearchStore
from backend.tests.test_research_terminal import timing_snapshot


class AutopilotTest(TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.database = Path(self.directory) / "autopilot.sqlite3"
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        app = create_app(research_store=ResearchStore(self.database))
        self.app = app
        app.state.research.now = lambda: datetime(2026, 12, 2, 16, tzinfo=UTC)
        self.client = self.enterContext(TestClient(app))

    def test_dashboard_is_available_before_the_first_research_report(self):
        response = self.client.get("/api/v1/research/autopilot")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data["dataMode"], data["method"], data["reportId"]), ("demo", "rules", None))
        self.assertTrue(data["actions"])
        self.assertEqual(len(data["checkpoints"]), 3)
        self.assertEqual((data["preferences"]["baseCurrency"], data["portfolio"]["baseCurrency"]), ("USD", "USD"))
        self.assertEqual((data["portfolio"]["fxStatus"], data["portfolio"]["riskPositionCount"]), ("demo", 0))
        self.assertTrue(any(item["kind"] == "data" for item in data["notifications"]))
        action = next(item for item in data["actions"] if item["instrumentId"] == "XNAS:MU")
        self.assertIsNotNone(action["return1mPct"])
        self.assertIsNotNone(action["return1yPct"])
        self.assertEqual(action["trend"], "up")
        self.assertGreaterEqual(len(action["evidenceIds"]), 3)
        self.assertEqual(data["preferences"], {
            "revision": 0, "riskProfile": "balanced", "baseCurrency": "USD", "maxPositionWeightPct": 25.0,
            "buyThresholdPct": 2.0, "reduceThresholdPct": 2.5, "notifyBrowser": True,
        })

    def test_dashboard_prices_a_local_position_without_an_archived_snapshot(self):
        saved = self.client.put("/api/v1/research/portfolio/positions?createOnly=true", json={
            "instrumentId": "XNAS:MU", "quantity": 1, "entryPrice": 100, "sector": "半导体", "leverage": 1,
        })
        self.assertEqual(saved.status_code, 200)
        data = self.client.get("/api/v1/research/autopilot").raise_for_status().json()
        self.assertEqual((data["portfolio"]["positionCount"], data["portfolio"]["pricedPositionCount"]), (1, 1))
        action = next(item for item in data["actions"] if item["instrumentId"] == "XNAS:MU")
        self.assertEqual(action["action"], "consider_reduce")
        self.assertAlmostEqual(action["positionWeightPct"], 100.0)
        self.assertEqual(action["positionCapPct"], 25.0)

    def test_preferences_change_thresholds_and_reject_stale_revisions(self):
        payload = {
            "revision": 0, "riskProfile": "defensive", "baseCurrency": "USD", "maxPositionWeightPct": 100,
            "buyThresholdPct": 1.2, "reduceThresholdPct": 0.5, "notifyBrowser": False,
        }
        saved = self.client.put("/api/v1/research/autopilot/preferences", json=payload)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["revision"], 1)
        self.assertEqual(saved.json()["notifyBrowser"], False)
        stale = self.client.put("/api/v1/research/autopilot/preferences", json=payload)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["detail"], "autopilot_preferences_changed")

        saved_position = self.client.put("/api/v1/research/portfolio/positions?createOnly=true", json={
            "instrumentId": "XNAS:MU", "quantity": 1, "entryPrice": 100, "sector": "半导体", "leverage": 1,
        })
        self.assertEqual(saved_position.status_code, 200)
        data = self.client.get("/api/v1/research/autopilot").raise_for_status().json()
        action = next(item for item in data["actions"] if item["instrumentId"] == "XNAS:MU")
        self.assertEqual(action["action"], "consider_reduce")
        self.assertIn("0.50%", action["rationale"])

        changed = payload | {"revision": 1, "baseCurrency": "CNY"}
        saved = self.client.put("/api/v1/research/autopilot/preferences", json=changed)
        self.assertEqual(saved.status_code, 200)
        data = self.client.get("/api/v1/research/autopilot").raise_for_status().json()
        self.assertEqual((data["preferences"]["baseCurrency"], data["portfolio"]["baseCurrency"]), ("CNY", "CNY"))

    def test_stale_live_mark_is_review_only(self):
        engine = self.app.state.research
        mark = MarketMark(
            id="XNAS:MU", name="Micron Technology", category="equity", value=100,
            unit="USD", move=-8, moveUnit="percent", asOf=engine.now(), date=engine.now().date(),
            source="finnhub", status="stale", evidenceId="stale-mark",
        )
        portfolio = _portfolio(engine, engine.now())
        actions = _actions(engine, [mark], None, portfolio, _preferences(engine), engine.now())
        action = next(item for item in actions if item.instrumentId == "XNAS:MU")
        self.assertEqual(action.action, "review")
        self.assertEqual(action.headline, "行情不可用，暂停买卖判断")
        self.assertNotIn(action.action, ("consider_buy", "consider_reduce"))

    def test_cross_currency_position_uses_real_fx_for_value_and_risk_weight(self):
        engine = self.app.state.research
        usd_overview = engine.overview("XNAS:MU")
        cny_instrument = usd_overview.instrument.model_copy(update={
            "id": "TEST:CNY", "symbol": "CNYTEST", "currency": "CNY", "quote": "CNY",
        })
        cny_overview = usd_overview.model_copy(update={"instrument": cny_instrument})
        ledger = PositionLedger(
            positions=[PortfolioPosition(instrumentId="TEST:CNY", quantity=1, entryPrice=700, sector="测试")],
            revision=0, operations=OperationPage(items=[], nextCursor=None), realizedByCurrency={},
        )
        reference = FxReference(
            quote="CNY", source="frankfurter", status="fresh", fetchedAt=engine.now(),
            points=[FxPoint(day=engine.now().date(), rate=7)],
        )
        engine.instruments["TEST:CNY"] = cny_instrument
        with patch.object(engine.store, "priced_ledger", return_value=(ledger, {})), \
             patch.object(engine, "overview", side_effect=lambda instrument_id: cny_overview if instrument_id == "TEST:CNY" else usd_overview), \
             patch.object(engine.fx, "references", return_value={"CNY": reference}):
            portfolio = _portfolio(engine, engine.now(), "USD")
        expected = cny_overview.bars[-1].close / 7
        self.assertAlmostEqual(portfolio.marketValue, expected)
        self.assertAlmostEqual(portfolio.riskMarketValue, expected)
        self.assertEqual((portfolio.riskPositionCount, portfolio.fxStatus), (1, "demo"))
        self.assertAlmostEqual(portfolio.positionWeights["TEST:CNY"], 1.0)
        self.assertEqual((portfolio.fxRates[0].quote, portfolio.fxRates[0].rate), ("CNY", 7.0))

    def test_live_cross_currency_fx_is_marked_fresh(self):
        engine = self.app.state.research
        reference = FxReference(
            quote="CNY", source="frankfurter", status="fresh", fetchedAt=engine.now(),
            points=[FxPoint(day=engine.now().date(), rate=7)],
        )
        with patch.object(engine.fx, "references", return_value={"CNY": reference}), \
             patch("backend.research_autopilot.demo_data_enabled", return_value=False):
            portfolio = _portfolio(engine, engine.now(), "CNY")
        self.assertEqual(portfolio.fxStatus, "fresh")
        self.assertEqual(portfolio.fxRates[0].source, "frankfurter")

    def test_saved_thesis_is_visible_before_the_first_research_review(self):
        engine = self.app.state.research
        saved = engine.store.save_thesis(ThesisDraft(
            title="存储周期能否改善利润",
            description="跟踪供需、库存和合同价，等待下一次披露验证。",
            instruments=["XNAS:MU"], status="challenged",
            hypotheses=[ThesisHypothesis(
                text="合同价回升能改善利润率", invalidation=["库存继续上升"], nextCheck="下一次财报后复核",
            )],
        ), engine.now())

        data = self.client.get("/api/v1/research/autopilot").raise_for_status().json()
        thesis = next(item for item in data["theses"] if item["thesisId"] == saved.id)
        self.assertEqual((thesis["status"], thesis["action"]), ("challenged", "reduce_risk"))
        self.assertIn("跟踪供需", thesis["summary"])
        self.assertEqual(thesis["nextCheck"], "下一次财报后复核")

        position = self.client.put("/api/v1/research/portfolio/positions?createOnly=true", json={
            "instrumentId": "XNAS:MU", "quantity": 1, "entryPrice": 100, "sector": "半导体", "leverage": 1,
        })
        self.assertEqual(position.status_code, 200)
        preferences = {"revision": 0, "riskProfile": "balanced", "baseCurrency": "USD", "maxPositionWeightPct": 100,
                       "buyThresholdPct": 2, "reduceThresholdPct": 2.5, "notifyBrowser": True}
        self.client.put("/api/v1/research/autopilot/preferences", json=preferences).raise_for_status()
        action = next(item for item in self.client.get("/api/v1/research/autopilot").json()["actions"]
                      if item["instrumentId"] == "XNAS:MU")
        self.assertEqual(action["action"], "consider_reduce")
        self.assertIn("存储周期能否改善利润", action["rationale"])

    def test_web_push_subscription_lifecycle_and_test_delivery(self):
        config = self.client.get("/api/v1/research/autopilot/push/config")
        self.assertEqual(config.status_code, 200)
        self.assertTrue(config.json()["enabled"])
        self.assertIsInstance(config.json()["publicKey"], str)
        self.assertEqual((config.json()["subscriptionCount"], config.json()["failedCount"]), (0, 0))
        subscription = {
            "endpoint": "https://push.example.test/send/unit",
            "expirationTime": None,
            "keys": {"p256dh": "A" * 32, "auth": "B" * 16},
        }
        saved = self.client.put("/api/v1/research/autopilot/push/subscription", json=subscription)
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["subscribed"])
        self.assertEqual(saved.json()["subscriptionCount"], 1)
        with patch.object(self.app.state.web_push, "send_test", return_value=[PushDelivery("id", True)]):
            sent = self.client.post("/api/v1/research/autopilot/push/test")
        self.assertEqual(sent.json(), {"sent": 1, "removed": 0})
        removed = self.client.request("DELETE", "/api/v1/research/autopilot/push/subscription", json=subscription)
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(removed.json()["subscribed"])

    def test_viewing_push_status_does_not_register_or_reset_failed_deliveries(self):
        path = "/api/v1/research/autopilot/push/subscription"
        subscription = {
            "endpoint": "https://push.example.test/send/existing",
            "expirationTime": None, "keys": {"p256dh": "A" * 32, "auth": "B" * 16},
        }
        service = self.app.state.web_push

        def check(data):
            return self.client.post(path + "/status", json=data).raise_for_status().json()

        absent = {"registered": False, "failed": False}
        self.assertEqual(check(subscription), absent)
        self.assertEqual(service.count(), 0)
        self.client.put(path, json=subscription).raise_for_status()
        self.assertEqual(check(subscription), {"registered": True, "failed": False})
        service.store.mark_push_subscription(sha256(subscription["endpoint"].encode()).hexdigest(), "temporary")
        before = service.status()
        self.assertEqual(check(subscription), {"registered": True, "failed": True})
        self.assertEqual(check({**subscription, "keys": {"p256dh": "C" * 32, "auth": "B" * 16}}), absent)
        self.assertEqual(check({**subscription, "endpoint": "https://push.example.test/send/other"}), absent)
        self.assertEqual(service.status(), before)
        self.client.request("DELETE", path, json=subscription).raise_for_status()
        self.assertEqual(check(subscription), absent)
        self.assertEqual(service.count(), 0)

    def test_web_push_cleanup_removes_provider_rejected_endpoints(self):
        subscription = {
            "endpoint": "https://push.example.test/send/gone",
            "expirationTime": None,
            "keys": {"p256dh": "C" * 32, "auth": "D" * 16},
        }
        self.client.put("/api/v1/research/autopilot/push/subscription", json=subscription).raise_for_status()
        endpoint = self.app.state.web_push.store.push_subscriptions()[0]["endpoint"]
        self.app.state.web_push.store.mark_push_subscription(
            sha256(endpoint.encode()).hexdigest(), "WebPushException 410 Gone",
        )
        status = self.client.get("/api/v1/research/autopilot/push/config").json()
        self.assertEqual(status["failedCount"], 1)
        cleaned = self.client.post("/api/v1/research/autopilot/push/cleanup")
        self.assertEqual(cleaned.json(), {"removed": 1, "subscriptionCount": 0})

    def _prices(self, currency="USD"):
        engine = self.app.state.research
        instrument = engine.instruments["XNAS:MU"].model_copy(update={"currency": currency, "quote": currency})
        through = datetime(2026, 12, 2, 21, tzinfo=UTC)
        return timing_snapshot(instrument, "yfinance", through, [
            (date(2026, 11, 30), 98), (date(2026, 12, 1), 100), (through.date(), 110),
        ])

    def _value(self, positions, prices, currency="USD", references=None):
        engine = self.app.state.research
        now = datetime(2026, 12, 2, 23, tzinfo=UTC)
        ledger = PositionLedger(positions=positions, revision=0, operations=OperationPage(items=[], nextCursor=None),
                                realizedByCurrency={})
        with patch.object(engine.store, "priced_ledger", return_value=(ledger, prices)), \
             patch.object(engine, "overview", side_effect=RuntimeError("no other quote")), \
             patch.object(engine.fx, "references", return_value=references or {}):
            return _portfolio(engine, now, currency)

    def test_portfolio_compares_same_holdings_at_previous_close_and_entry(self):
        summary = self._value([PortfolioPosition(instrumentId="XNAS:MU", quantity=2, entryPrice=80)],
                              {"XNAS:MU": self._prices()})
        self.assertEqual((summary.marketValue, summary.dayPnl, summary.unrealizedPnl), (220, 20, 60))
        self.assertAlmostEqual(summary.dayReturnRatio, 0.1)
        self.assertAlmostEqual(summary.unrealizedReturnRatio, 0.375)
        self.assertEqual(summary.dayStartAt, datetime(2026, 12, 1, 21, tzinfo=UTC))
        self.assertEqual(summary.dayEndAt, datetime(2026, 12, 2, 21, tzinfo=UTC))

    def test_missing_cost_price_or_base_fx_is_not_zero_performance(self):
        row = PortfolioPosition(instrumentId="XNAS:MU", quantity=2)
        prices = {"XNAS:MU": self._prices()}
        no_cost = self._value([row], prices)
        self.assertEqual((no_cost.dayPnl, no_cost.unrealizedPnl, no_cost.unrealizedReturnRatio), (20, None, None))
        partial = self._value([row, PortfolioPosition(instrumentId="XNAS:AAPL", quantity=1)], prices)
        self.assertEqual((partial.marketValue, partial.missingPositionCount, partial.riskCoverageRatio), (220, 1, None))
        self.assertIsNone(partial.dayPnl)
        missing_base = self._value([row], prices, "CNY")
        self.assertEqual((missing_base.marketValue, missing_base.fxMissingPositionCount), (None, 1))
        self.assertEqual((missing_base.dayPnl, missing_base.riskPositionCount), (None, 0))

    def test_same_currency_needs_no_fx_and_stale_cross_rate_keeps_both_cost_and_value(self):
        row = PortfolioPosition(instrumentId="XNAS:MU", quantity=2, entryPrice=80)
        prices = {"XNAS:MU": self._prices("CNY")}
        local = self._value([row], prices, "CNY")
        self.assertEqual((local.marketValue, local.dayPnl, local.fxMissingPositionCount), (220, 20, 0))
        reference = FxReference(quote="CNY", source="frankfurter", status="stale",
                                fetchedAt=self.app.state.research.now(), points=[FxPoint(day=date(2026, 12, 1), rate=7)])
        stale = self._value([row], prices, "USD", {"CNY": reference})
        self.assertAlmostEqual(stale.marketValue, 220 / 7)
        self.assertAlmostEqual(stale.unrealizedPnl, 60 / 7)
        self.assertAlmostEqual(stale.unrealizedReturnRatio, 0.375)
        self.assertEqual((stale.fxStatus, stale.riskPositionCount, stale.dayPnl), ("mixed", 0, None))

    def test_incompatible_daily_windows_are_not_pooled(self):
        crypto = next(item for item in CryptoMarketProvider().instruments() if item.id == "CRYPTO:BTC-USD")
        btc = timing_snapshot(crypto, "coinbase", datetime(2026, 12, 2, tzinfo=UTC), [
            (date(2026, 11, 30), 120), (date(2026, 12, 1), 125),
        ])
        rows = [PortfolioPosition(instrumentId=key, quantity=1, entryPrice=100)
                for key in ("XNAS:MU", crypto.id)]
        summary = self._value(rows, {"XNAS:MU": self._prices(), crypto.id: btc})
        self.assertEqual((summary.marketValue, summary.unrealizedPnl), (235, 35))
        self.assertIsNone(summary.dayPnl)
        self.assertIsNone(summary.dayReturnRatio)
        self.assertIsNone(summary.dayStartAt)

    def test_weekly_move_is_not_a_daily_threshold_and_report_citations_are_resolvable(self):
        self.client.post("/api/v1/research/run", json={"period": "weekly"}).raise_for_status()
        engine = self.app.state.research
        report = engine.store.latest()
        mark = next(mark for mark in report.marks if mark.id in engine.instruments and mark.category == "equity")
        mark = mark.model_copy(update={"move": 70.0})
        preferences = _preferences(engine).model_copy(update={"buyThresholdPct": 20.0})
        actions = _actions(engine, [mark], report, _portfolio(engine, engine.now()), preferences, engine.now())
        item = next(row for row in actions if row.instrumentId == mark.id)
        self.assertNotEqual(item.action, "consider_buy")
        self.assertIn(mark.evidenceId, item.reportEvidenceIds)
        self.assertLessEqual(set(item.reportEvidenceIds), {row.id for row in report.evidence})
        self.assertEqual(len(set(item.evidenceIds)), len(item.evidenceIds))

    def test_saved_fresh_status_expires_at_read_time_without_changing_the_mark(self):
        engine = self.app.state.research
        previous = engine.now() - timedelta(days=2)
        mark = MarketMark(id="XNAS:MU", name="MU", category="equity", value=120, unit="USD", move=20,
                          moveUnit="percent", date=previous.date(), asOf=previous, source="yfinance",
                          status="fresh", evidenceId="archive")
        action = _actions(engine, [mark], None, _portfolio(engine, engine.now()), _preferences(engine), engine.now())[0]
        self.assertEqual((action.action, action.dataStatus, mark.status), ("review", "stale", "fresh"))

    def test_daily_review_uses_published_closes_without_relabeling_intraday_portfolio(self):
        engine = self.app.state.research
        position = PortfolioPosition(instrumentId="XNAS:MU", quantity=2, entryPrice=80)
        ledger = PositionLedger(positions=[position], revision=1, operations=OperationPage(items=[], nextCursor=None),
                                realizedByCurrency={})
        prices = {"XNAS:MU": self._prices()}
        mark = MarketMark(id="XNAS:MU", name="MU", category="equity", value=110, unit="USD", move=10,
                          moveUnit="percent", date=date(2026, 12, 2), asOf=datetime(2026, 12, 2, 21, tzinfo=UTC),
                          source="yfinance", status="fresh", evidenceId="published")
        opening = datetime(2026, 12, 3, 14, 30, tzinfo=UTC)
        published = opening.replace(hour=21, minute=20)
        self.assertEqual(analyze_portfolio([position], prices, now=opening).positions[0].status, "stale")
        for now, expected in ((opening, "fresh"), (published - timedelta(seconds=1), "fresh"), (published, "stale")):
            with self.subTest(now=now):
                portfolio = _portfolio(engine, now, sources=(ledger, prices))
                self.assertEqual(portfolio.riskPositionCount, int(expected == "fresh"))
                self.assertEqual(portfolio.dayPnl, 20 if expected == "fresh" else None)
                action = _actions(engine, [mark], None, portfolio, _preferences(engine), now)[0]
                self.assertEqual(action.dataStatus, expected)
        self.assertEqual(mark.status, "fresh")

    def test_non_instrument_marks_cannot_hide_a_watched_equity(self):
        engine = self.app.state.research
        self.client.post("/api/v1/research/run", json={"period": "intraday"}).raise_for_status()
        report = engine.store.latest()
        dummy = report.marks[0]
        full = report.model_copy(update={"marks": [dummy.model_copy(update={"category": "macro", "id": f"rate{i}"})
                                                  for i in range(24)]})
        with patch.object(engine.store, "latest", return_value=full), \
             patch.object(engine.store, "watched_instruments", return_value=["XNAS:MU"]), \
             patch.object(engine.store, "snapshot", side_effect=lambda key: self._prices() if key == "XNAS:MU" else None), \
             patch("backend.research_autopilot.demo_data_enabled", return_value=False), \
             patch.object(engine, "overview", side_effect=AssertionError("no network on watchlist gaps")):
            data = dashboard_for(engine)
        self.assertEqual([row.instrumentId for row in data.actions], ["XNAS:MU"])
        self.assertTrue(any("尚无完整日线" in note for note in data.limitations))

    def test_review_times_are_stable_until_the_next_published_session(self):
        now = datetime(2026, 11, 27, 17, 45, tzinfo=UTC)
        early = now.replace(hour=18, minute=20)
        monday = datetime(2026, 11, 30, 21, 20, tzinfo=UTC)
        friday = datetime(2026, 12, 4, 21, 20, tzinfo=UTC)
        def times(instant):
            return [row.dueAt for row in _checkpoints(instant)]

        self.assertEqual(times(now), [early, early, monday])
        self.assertEqual(times(early - timedelta(seconds=1)), times(now))
        self.assertEqual(times(early), [monday, friday, monday])
        self.assertEqual(times(datetime(2026, 11, 29, 17, tzinfo=UTC)), times(early))
        december = datetime(2026, 12, 31, 21, 20, tzinfo=UTC)
        self.assertEqual(times(december)[0], datetime(2027, 1, 4, 21, 20, tzinfo=UTC))

    def test_push_respects_mute_and_rebaselines_on_reenable(self):
        engine = self.app.state.research
        service = self.app.state.web_push
        notification = SimpleNamespace(id="new1", level="priority", action="private", kind="price",
                                       instrumentIds=["XNAS:MU"], detail="private portfolio")
        dashboard = SimpleNamespace(dataMode="live", preferences=_preferences(engine), notifications=[notification],
                                    actions=[SimpleNamespace(instrumentId="XNAS:MU", dataStatus="fresh")])
        read = Mock(return_value=dashboard)
        with patch.object(service, "count", return_value=1), \
             patch.object(service, "send_all", return_value=[PushDelivery("id", True)]) as send:
            revision = _deliver_autopilot_changes(engine, service, read, None)
            send.assert_not_called()
            engine.store.save_autopilot_preferences({"notifyBrowser": False}, revision)
            notification.id = "muted"
            self.assertIsNone(_deliver_autopilot_changes(engine, service, read, revision))
            self.assertEqual(read.call_count, 1)
            engine.store.save_autopilot_preferences({"notifyBrowser": True}, revision + 1)
            dashboard.preferences = _preferences(engine)
            revision = _deliver_autopilot_changes(engine, service, read, None)
            send.assert_not_called()
            notification.id = "new2"
            _deliver_autopilot_changes(engine, service, read, revision)
            _deliver_autopilot_changes(engine, service, read, revision)
            send.assert_called_once()
            self.assertNotIn("private", str(send.call_args))
            self.assertNotIn("XNAS:MU", str(send.call_args))
