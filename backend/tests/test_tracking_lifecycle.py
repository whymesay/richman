import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from requests import Response

from backend.app import create_app
from backend.crypto import CryptoMarketProvider, CryptoSource
from backend.polymarket import PredictionMarkets, get_prediction_markets
from backend.polymarket_source import DEMO_OPEN, Book, DemoPolymarket, UpstreamUnavailable
from backend.research_analysis import BTC_ID
from backend.research_models import MonitorDraft, PolymarketTracking
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
BASELINE = datetime(2026, 12, 2, 16, 0, 13, tzinfo=UTC)
END = BASELINE + timedelta(minutes=135)
RULES = "Resolves Yes if the designated BTC/USD settlement price is at least 100 USD at expiry."
REASON = "合约按 BTC/USD 结算价格判定。"


class BtcPriceBook(DemoPolymarket):
    name = "polymarket"
    midpoint = Decimal("0.50")
    offline = False
    market_requests = 0

    def __init__(self, clock, *, end=END):
        self.clock = clock
        self.end = end

    async def markets(self, condition_id=None):
        self.market_requests += 1
        if self.offline:
            raise UpstreamUnavailable
        row, = await super().markets(condition_id)
        return [{**row, "question": "Will BTC/USD reach 100 at expiry?", "description": RULES, "endDate": self.end.isoformat()}]

    async def book(self, condition_id, asset_id):
        return Book(self.midpoint - Decimal("0.02"), self.midpoint + Decimal("0.02"),
                    self.clock(), Decimal(300), Decimal(200))


class TrackingLifecycleTest(TestCase):
    def test_tracking_survives_restart_and_recovers_until_expiry(self):
        self.now = BASELINE - timedelta(minutes=15)
        database = Path(self.enterContext(TemporaryDirectory())) / "tracking.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_LOCAL_MODEL_URL": "http://127.0.0.1:8007/v1", "RICHMAN_LOCAL_MODEL": "tracking-fixture",
            "RICHMAN_RESEARCH_NOTIFICATION_URLS": "json://127.0.0.1/tracking-qa",
            "RICHMAN_RESEARCH_APP_URL": "https://richman.example.test",
        }, clear=True))
        self.enterContext(patch.object(logging.getLogger("apprise"), "disabled"))
        source = BtcPriceBook(lambda: self.now)
        minute_start = BASELINE.replace(second=0)
        requested_minutes = []
        model_payloads = []

        def minute(instrument, at):
            requested_minutes.append((instrument.id, at))
            return {minute_start: 100, minute_start + timedelta(minutes=30): 110}.get(at)

        def daily(_, start, end):
            for days in range((end - start).days):
                stamp = datetime.combine(start + timedelta(days=days), datetime.min.time(), UTC)
                yield int(stamp.timestamp()) * 1000, 100, 101, 99, 100, 1

        def make_app():
            crypto = CryptoMarketProvider([CryptoSource("coinbase", "Coinbase Exchange", daily, minute)], clock=lambda: self.now)
            app = create_app(crypto_provider=crypto, research_store=ResearchStore(database))
            engine = app.state.research
            engine.now = lambda: self.now
            engine.assets = [BTC_ID]
            markets = PredictionMarkets(source, now=engine.now, elapsed=lambda: self.now.timestamp())
            app.dependency_overrides[get_prediction_markets] = lambda: markets
            return app, engine, markets

        def model_response(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            model_payloads.append(payload)
            summary = [{"factRef": fact["ref"], "evidenceIds": fact["refs"]} for fact in payload["numericFacts"]
                       if fact["metric"] in ("probability_change", "btc_window_return")]
            reading = {"headline": "盘口观察", "summary": summary, "risks": [], "nextChecks": [
                {"text": "核对成交方向和结算来源。", "evidenceIds": [payload["evidence"][0]["ref"]]},
            ]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"reading": reading})}}]})

        factory = httpx.AsyncClient
        self.enterContext(patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **options: factory(
            transport=httpx.MockTransport(model_response), **options)))
        acknowledgment = Response()
        acknowledgment.status_code = 200
        acknowledgment._content = b"{}"
        sent = self.enterContext(patch("requests.sessions.Session.send", autospec=True, return_value=acknowledgment))

        def scheduled(client, engine, markets, minutes, midpoint, expected_reason):
            self.now = BASELINE + timedelta(minutes=minutes)
            source.midpoint = Decimal(midpoint)
            client.portal.call(engine._run_due_monitors, markets)
            client.portal.call(engine.deliver_notifications)
            run = next(row for row in client.get(f"{ROOT}/runs").raise_for_status().json() if row["taskId"] == rolling)
            self.assertEqual(run["reason"], expected_reason)
            return run

        def evidence(client, report_id, ref):
            return client.get(f"{ROOT}/evidence/{ref}", params={"reportId": report_id}).raise_for_status().json()

        app, engine, markets = make_app()
        with TestClient(app) as client:
            draft = {"name": "BTC 结算问题", "trigger": "probability", "conditionId": DEMO_OPEN, "probabilityOutcome": "Yes",
                     "instruments": [BTC_ID], "intervalMinutes": 15, "thresholdPp": 8}
            rolling = client.post(f"{ROOT}/monitors", json={**draft, "notify": True, "polymarketTracking": {
                "mode": "rolling_hour", "associationReason": REASON,
            }}).raise_for_status().json()["id"]
            adjacent = client.post(f"{ROOT}/monitors", json={**draft, "name": "相邻对照", "polymarketTracking": {
                "mode": "adjacent", "associationReason": REASON,
            }}).raise_for_status().json()["id"]
            scheduled(client, engine, markets, 0, "0.50", "probability_baseline_initialized")
            scheduled(client, engine, markets, 15, "0.54", "probability_below_threshold")
            sent.assert_not_called()
            first = scheduled(client, engine, markets, 30, "0.58", None)
            self.assertEqual(first["status"], "completed")
            self.assertEqual([(item["status"], item["attempts"]) for item in first["deliveries"]], [("sent", 1)])
            sent.assert_called_once()

        app, engine, markets = make_app()
        with TestClient(app) as client:
            scheduled(client, engine, markets, 45, "0.62", "probability_window_already_alerted")
            self.assertEqual(client.get(f"{ROOT}/history", params={"task": adjacent}).raise_for_status().json(), [])
            sent.assert_called_once()
            report_id = first["id"]
            report = client.get(f"{ROOT}/history/{report_id}").raise_for_status().json()
            self.assertEqual(report["method"], "local_model")
            signal, = (row for row in report["signals"] if row["kind"] == "probability")
            current_ref, previous_ref, btc_ref = signal["evidenceIds"]
            current, previous, btc = (evidence(client, report_id, ref) for ref in signal["evidenceIds"])
            self.assertEqual(previous["value"], 50)
            self.assertAlmostEqual(current["value"], 58)
            self.assertEqual(datetime.fromisoformat(previous["observedAt"]), BASELINE)
            self.assertEqual(datetime.fromisoformat(current["observedAt"]), BASELINE + timedelta(minutes=30))
            self.assertEqual(current["polymarket"]["rulesText"], RULES)
            self.assertEqual(current["polymarket"]["association"], {
                "status": "confirmed", "instruments": [BTC_ID], "reason": REASON, "topic": None,
            })
            self.assertEqual(([row["delta"] for row in report["changes"] if row["unit"] == "pp"], btc["source"]), ([8], "coinbase"))
            self.assertAlmostEqual(btc["value"], 10)
            operands = [evidence(client, report_id, ref) for ref in btc["calculation"]["inputEvidenceIds"]]
            self.assertEqual([row["value"] for row in operands], [100, 110])
            self.assertEqual(requested_minutes, [(BTC_ID, minute_start), (BTC_ID, minute_start + timedelta(minutes=30))])
            self.assertEqual([row["evidenceIds"] for row in report["reading"]["summary"]], [[current_ref, previous_ref], [btc_ref]])
            self.assertIn("日线不能代替", model_payloads[0]["question"])
            body = json.loads(sent.call_args.args[1].body)["message"]
            for text in ("50.00%", "58.00%", "+8.00 个百分点", "16:00:13", "16:30:13", "价差", "300 / 200", REASON,
                         "BTC/USD 同窗口收益率", RULES, "核对成交方向和结算来源", f"/history/{report_id}"):
                self.assertIn(text, body)

            source.offline = True
            failed = scheduled(client, engine, markets, 60, "0.45", "probability_upstream_unavailable")
            self.assertEqual(failed["status"], "failed")
            monitor = next(row for row in client.get(f"{ROOT}/monitors").json() if row["id"] == rolling)
            self.assertEqual(datetime.fromisoformat(monitor["nextRetryAt"]), BASELINE + timedelta(minutes=65))
            source.offline = False
            recovered = scheduled(client, engine, markets, 65, "0.45", None)
            self.assertEqual((recovered["status"], recovered["retryAttempt"]), ("completed", 1))
            self.assertEqual(sent.call_count, 2)
            second = client.get(f"{ROOT}/history/{recovered['id']}").raise_for_status().json()
            signal, = (row for row in second["signals"] if row["kind"] == "probability")
            second_base = evidence(client, second["id"], signal["evidenceIds"][1])
            self.assertEqual(second_base["value"], 54)
            missing = evidence(client, second["id"], signal["evidenceIds"][2])
            self.assertIsNone(missing["value"])
            body = json.loads(sent.call_args.args[1].body)["message"]
            self.assertIn("BTC/USD 同窗口分钟行情缺失", body)
            self.assertIn("仅有 coinbase 日线", body)

            scheduled(client, engine, markets, 130, "0.46", "probability_baseline_initialized")
            source.offline = True
            previous_fetches = source.market_requests
            closed = scheduled(client, engine, markets, 135, "0.99", "probability_market_closed")
            self.assertEqual(closed["status"], "skipped")
            self.assertEqual(source.market_requests, previous_fetches)
            state = next(row for row in client.get(f"{ROOT}/monitors").json() if row["id"] == rolling)
            self.assertEqual((state["enabled"], state["nextRetryAt"]), (False, None))
            self.assertEqual(sent.call_count, 2)
            self.assertEqual(len(client.get(f"{ROOT}/history", params={"task": rolling}).raise_for_status().json()), 2)

    def test_hourly_rolling_monitor_keeps_a_baseline_with_scheduler_jitter(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_RESEARCH_NOTIFICATION_URLS": "json://127.0.0.1/tracking-qa",
        }, clear=True))
        self.enterContext(patch.object(logging.getLogger("apprise"), "disabled"))
        sent = self.enterContext(patch("backend.research.send_research_notification", return_value=True))
        now = BASELINE
        quote_delay = timedelta(seconds=7)
        end = BASELINE + timedelta(hours=6)
        source = BtcPriceBook(lambda: now - quote_delay, end=end)
        markets = PredictionMarkets(source, now=lambda: now, elapsed=lambda: now.timestamp())
        database = Path(self.enterContext(TemporaryDirectory())) / "hourly.sqlite3"
        monitor = ResearchStore(database).save_monitor(MonitorDraft(
            name="每小时滚动观察", trigger="probability", conditionId=DEMO_OPEN, intervalMinutes=60, notify=True,
            polymarketTracking=PolymarketTracking(mode="rolling_hour", marketEndUtc=end),
        ), BASELINE)
        app = create_app(research_store=ResearchStore(database))
        engine = app.state.research
        engine.now = lambda: now
        engine.assets = []

        with TestClient(app) as client:
            def tick(minutes, midpoint, *, seconds=0):
                nonlocal now
                now = BASELINE + timedelta(minutes=minutes, seconds=seconds)
                source.midpoint = Decimal(midpoint)
                client.portal.call(engine._run_due_monitors, markets)
                client.portal.call(engine.deliver_notifications)
                return client.get(f"{ROOT}/runs").raise_for_status().json()[0]

            def check_alert(count, delta, previous_at):
                reports = client.get(f"{ROOT}/history", params={"task": monitor.id}).raise_for_status().json()
                self.assertEqual(len(reports), count)
                self.assertEqual(sent.await_count, count)
                report_id = reports[0]["id"]
                report = client.get(f"{ROOT}/history/{report_id}").raise_for_status().json()
                change, = report["changes"]
                self.assertEqual(change["delta"], delta)
                for ref, stamp in ((change["previousEvidenceId"], previous_at), (change["evidenceId"], now)):
                    item = client.get(f"{ROOT}/evidence/{ref}", params={"reportId": report_id}).raise_for_status().json()
                    self.assertEqual(datetime.fromisoformat(item["observedAt"]), stamp - quote_delay)

            self.assertEqual(tick(0, "0.50")["reason"], "probability_baseline_initialized")
            tick(30, "0.50")
            tick(60, "0.62")
            check_alert(1, 12, BASELINE)

            same_direction = tick(90, "0.62")
            tick(120, "0.47", seconds=1)
            check_alert(2, -15, BASELINE + timedelta(minutes=90))
            self.assertEqual(same_direction["reason"], "probability_window_already_alerted")
            tick(150, "0.47", seconds=1)
            tick(180, "0.64", seconds=2)
            check_alert(3, 17, BASELINE + timedelta(minutes=150, seconds=1))

            source.offline = True
            for attempt, minutes in enumerate((210, 215, 220, 225)):
                failed = tick(minutes, "0.80", seconds=2)
                self.assertEqual((failed["reason"], failed["retryAttempt"]), ("probability_upstream_unavailable", attempt))
            state, = client.get(f"{ROOT}/monitors").raise_for_status().json()
            self.assertEqual((state["intervalMinutes"], state["nextRetryAt"]), (60, None))
            self.assertEqual(sent.await_count, 3)

            source.offline = False
            self.assertEqual(tick(260, "0.80", seconds=3)["reason"], "probability_baseline_initialized")
            self.assertEqual(sent.await_count, 3)
            tick(290, "0.72", seconds=3)
            check_alert(4, -8, BASELINE + timedelta(minutes=260, seconds=3))
