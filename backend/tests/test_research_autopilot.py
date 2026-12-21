from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.exchange_rates import FxPoint, FxReference
from backend.research_autopilot import _actions, _portfolio, _preferences
from backend.research_metrics import PortfolioPosition
from backend.research_positions import OperationPage, PositionLedger
from backend.research_push import PushDelivery
from backend.research_models import MarketMark, ThesisDraft, ThesisHypothesis
from backend.research_store import ResearchStore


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
