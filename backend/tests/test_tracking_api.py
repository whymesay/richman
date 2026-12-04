import json
from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.polymarket import OutcomeQuote, PredictionDetail
from backend.polymarket_source import DEMO_OPEN, UpstreamUnavailable
from backend.research_analysis import BTC_ID


ROOT = "/api/v1/research/monitors"
NOW = datetime(2026, 12, 2, 16, tzinfo=UTC)
END = NOW + timedelta(days=1)


class TrackingApiTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS": json.dumps({DEMO_OPEN: {
                "instruments": [BTC_ID], "reason": "Deployment association", "status": "confirmed",
            }}),
        }, clear=True))
        app = create_app(crypto_provider=CryptoMarketProvider.from_env())
        app.state.research.now = lambda: NOW
        self.detail = PredictionDetail(
            conditionId=DEMO_OPEN, question="Who wins?", eventTitle=None, eventSlug=None, marketSlug=None,
            marketUrl=None, source="polymarket", marketEndUtc=END, tradingStatus="open",
            outcomeLabels=("Boston Celtics", "New York Knicks"), rulesText=None, clarifications=None,
            resolutionSourceName=None, resolutionSourceUrls=[], resolutionStatus="pending", settlementResult=None,
            outcomes=(OutcomeQuote(label="Boston Celtics", assetId="1", reason="upstream_unavailable"),
                      OutcomeQuote(label="New York Knicks", assetId="2")),
        )
        self.lookup = AsyncMock(return_value=self.detail)
        self.enterContext(patch("backend.polymarket.PredictionMarkets.probability_detail", self.lookup))
        self.client = self.enterContext(TestClient(app))
        self.draft = {
            "name": "Track the winner", "trigger": "probability", "conditionId": DEMO_OPEN,
            "probabilityOutcome": "boston celtics", "instruments": [],
            "polymarketTracking": {"marketEndUtc": "2099-01-01T00:00:00Z"},
        }

    def test_contract_only_roundtrip_and_legacy_pause(self):
        response = self.client.post(ROOT, json=self.draft)
        self.assertEqual(response.status_code, 201, response.text)
        created = response.json()
        self.assertEqual(created["probabilityOutcome"], "Boston Celtics")
        self.assertEqual(created["instruments"], [])
        self.assertEqual(created["polymarketTracking"], {
            "mode": "adjacent", "marketEndUtc": "2026-12-03T16:00:00Z", "associationReason": None,
        })
        self.assertEqual(self.client.get(ROOT).json(), [created])
        target = f"{ROOT}/{created['id']}"
        self.lookup.assert_awaited_once_with(DEMO_OPEN, "boston celtics")
        self.lookup.reset_mock()
        self.lookup.side_effect = UpstreamUnavailable

        legacy = {key: value for key, value in self.draft.items() if key != "polymarketTracking"}
        legacy.update(revision=created["revision"], enabled=False, name="Paused")
        mismatch = self.client.put(target, json={**legacy, "instruments": [BTC_ID]})
        self.assertEqual(mismatch.json(), {"detail": "polymarket_tracking_update_required"})
        response = self.client.put(target, json=legacy)
        self.assertEqual(response.status_code, 200, response.text)
        paused = response.json()
        self.assertFalse(paused["enabled"])
        self.assertEqual(paused["polymarketTracking"], created["polymarketTracking"])
        self.assertEqual(paused["probabilityOutcome"], "Boston Celtics")
        self.assertEqual(self.client.get(ROOT).json(), [paused])
        stale = self.client.put(target, json=legacy)
        self.assertEqual((stale.status_code, stale.json()), (409, {"detail": "monitor_changed"}))
        self.lookup.assert_not_awaited()
        response = self.client.put(target, json={**legacy, "revision": paused["revision"], "enabled": True})
        self.assertEqual((response.status_code, response.json()), (503, {"detail": "probability_upstream_unavailable"}))
        self.assertEqual(self.client.get(ROOT).json(), [paused])

    def test_tracking_shape_and_btc_association(self):
        for changes, code in (
            ({"trigger": "interval"}, "polymarket_tracking_requires_probability_trigger"),
            ({"conditionId": None}, "probability_market_required"),
            ({"instruments": [BTC_ID]}, "polymarket_association_reason_required"),
            ({"polymarketTracking": {"associationReason": "No instrument"}},
             "polymarket_association_instruments_required"),
            ({"polymarketTracking": {"mode": "rolling_hour"}, "intervalMinutes": 61},
             "polymarket_rolling_interval_too_long"),
        ):
            with self.subTest(changes=changes):
                response = self.client.post(ROOT, json={**self.draft, **changes})
                self.assertEqual((response.status_code, response.json()), (422, {"detail": code}))
        self.lookup.assert_not_awaited()
        response = self.client.post(ROOT, json={
            **self.draft, "instruments": [BTC_ID], "intervalMinutes": 60,
            "polymarketTracking": {"mode": "rolling_hour", "associationReason": "Compare with BTC directly"},
        })
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["polymarketTracking"]["associationReason"], "Compare with BTC directly")

    def test_source_errors_and_legacy_drafts(self):
        response = self.client.post(ROOT, json={**self.draft, "probabilityOutcome": "Yes"})
        self.assertEqual((response.status_code, response.json()), (422, {"detail": "probability_outcome_unavailable"}))
        for detail, status, code in (
            (None, 404, "probability_market_not_found"),
            (self.detail.model_copy(update={"tradingStatus": "closed"}), 409, "probability_market_closed"),
            (self.detail.model_copy(update={"marketEndUtc": NOW}), 409, "probability_market_closed"),
            (self.detail.model_copy(update={"tradingStatus": "unknown"}), 503, "probability_upstream_unavailable"),
        ):
            with self.subTest(status=status, detail=detail):
                self.lookup.return_value = detail
                response = self.client.post(ROOT, json=self.draft)
                self.assertEqual((response.status_code, response.json()), (status, {"detail": code}))
        self.lookup.side_effect = UpstreamUnavailable
        response = self.client.post(ROOT, json=self.draft)
        self.assertEqual((response.status_code, response.json()), (503, {"detail": "probability_upstream_unavailable"}))
        self.assertEqual(self.client.get(ROOT).json(), [])
        self.lookup.reset_mock()
        response = self.client.post(ROOT, json={
            **self.draft, "sourceClaim": {"reportId": "missing", "section": "summary", "claimIndex": 0},
        })
        self.assertEqual((response.status_code, response.json()), (404, {"detail": "report_not_found"}))
        self.lookup.assert_not_awaited()

        legacy = {"name": "Legacy", "trigger": "probability", "conditionId": DEMO_OPEN}
        response = self.client.post(ROOT, json=legacy)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["probabilityOutcome"], "Yes")
        self.assertIsNone(response.json()["polymarketTracking"])
        response = self.client.post(ROOT, json={**legacy, "probabilityOutcome": "Boston Celtics"})
        self.assertEqual(response.status_code, 422)
        self.lookup.assert_not_awaited()
