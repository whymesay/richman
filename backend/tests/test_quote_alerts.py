import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.integrations import IntegrationEdit
from backend.models import ExtendedQuote, Instrument, LatestQuote
from backend.research_alerts import AlertDraft, alerts, evaluate_alerts, remove_alert, save_alert, switch_alert
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
ALERTS = f"{ROOT}/alerts"
CHECK = f"{ALERTS}/check-quotes"
SETTINGS = f"{ROOT}/settings/integrations"
STOCK = "XNAS:AAPL"
COIN = "CRYPTO:BTC-USD"
OPEN = datetime(2026, 12, 21, 15, tzinfo=UTC)
RULE = {"name": "上穿", "kind": "quote", "instrumentId": STOCK, "comparison": "gte", "threshold": 100}


def tick(price, now=OPEN, source="yfinance"):
    return LatestQuote(price=price, asOf=now, dayChangePct=None, source=source)


def set_enabled(client, value):
    revision = client.get(SETTINGS).raise_for_status().json()["revision"]
    client.put(SETTINGS, json={"revision": revision, "changes": {"quoteAlertsEnabled": value}}).raise_for_status()


class LatestPriceAlertTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_QUOTE_ALERTS_ENABLED": "1", "quoteAlertsEnabled": "1",
        }, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "archive.sqlite3"
        self.provider = Mock(spec=["instruments", "latest_quote", "snapshot"])
        self.provider.instruments.return_value = (*DemoUsEquityProvider().instruments(), Instrument(
            id=COIN, symbol="BTC/USD", name="Bitcoin", currency="USD", timezone="UTC", mic=None,
            assetClass="crypto", base="BTC", quote="USD",
        ))
        self.now = OPEN
        self.provider.latest_quote.return_value = tick(100)
        self.app = create_app(self.provider, research_store=ResearchStore(self.path))
        self.app.state.research.now = lambda: self.now
        self.client = self.enterContext(TestClient(self.app))

    def create(self, **updates):
        return self.client.post(ALERTS, json=RULE | updates).raise_for_status().json()

    def check(self):
        return self.client.post(CHECK).raise_for_status().json()

    def center(self):
        return self.client.get(ALERTS).raise_for_status().json()

    def test_settings_only_and_no_requests_when_disabled_paused_or_empty(self):
        self.assertFalse(self.center()["quoteAlertsEnabled"])
        self.assertIsNone(self.client.get(f"{ALERTS}/latest").raise_for_status().json())
        for reply in (self.client.post(ALERTS, json=RULE), self.client.post(CHECK)):
            self.assertEqual((reply.status_code, reply.json()["detail"]), (409, "quote_alerts_disabled"))
        set_enabled(self.client, "1")
        self.assertTrue(self.center()["quoteAlertsEnabled"])
        self.assertEqual(self.check()["checked"], 0)
        rule = self.create()
        url = f"{ALERTS}/{rule['id']}"
        self.client.patch(url, json={"enabled": False}).raise_for_status()
        self.assertEqual(self.check()["checked"], 0)
        set_enabled(self.client, "0")
        self.assertEqual(self.client.patch(url, json={"enabled": True}).status_code, 409)
        self.assertFalse(self.center()["rules"][0]["enabled"])
        self.provider.latest_quote.assert_not_called()

    def test_deduplicates_symbols_and_keeps_daily_rules_and_hits_separate(self):
        set_enabled(self.client, "1")
        self.create()
        self.create(comparison="lte", threshold=100)
        daily = self.create(kind="price")
        self.assertEqual(self.check(), {"checked": 2, "triggered": 2, "closed": 0, "unavailable": 0, "unchanged": 0})
        self.provider.latest_quote.assert_called_once()
        self.provider.snapshot.assert_not_called()
        self.assertEqual(self.check()["unchanged"], 2)
        center = self.center()
        self.assertEqual(len(center["history"]), 2)
        self.assertEqual(self.client.get(f"{ALERTS}/latest").raise_for_status().json(), center["history"][0]["id"])
        self.assertEqual(next(r for r in center["rules"] if r["id"] == daily["id"]), daily)
        for hit in center["history"]:
            self.assertEqual((hit["kind"], hit["reportId"], hit["evidenceId"]), ("quote", None, None))
            self.assertEqual(hit["observation"], "2026-12-21 15:00:00 UTC · 100 USD")
        self.assertIsNone(self.client.get(f"{ROOT}/status").json()["reportId"])

    def test_missing_stale_future_extended_demo_or_reordered_ticks_cannot_rearm(self):
        set_enabled(self.client, "1")
        self.create()
        self.assertEqual(self.check()["triggered"], 1)
        self.now += timedelta(seconds=30)
        for value in (None, tick(90, self.now - timedelta(seconds=91)), tick(90, self.now + timedelta(seconds=1)),
                      tick(90, OPEN - timedelta(seconds=1)), tick(90, self.now, "demo"),
                      ExtendedQuote(**tick(90, self.now).model_dump(), session="premarket")):
            with self.subTest(value=value):
                self.provider.latest_quote.return_value = value
                self.assertEqual(self.check()["unavailable"], 1)
        self.provider.latest_quote.return_value = tick(90, OPEN)
        self.assertEqual(self.check()["unchanged"], 1)
        for value, expected in ((101, 0), (99, 0), (100, 1), (110, 0)):
            self.now += timedelta(seconds=1)
            self.provider.latest_quote.return_value = tick(value, self.now)
            self.assertEqual(self.check()["triggered"], expected)
        self.assertEqual(len(self.center()["history"]), 2)

    def test_equity_calendar_skips_after_hours_and_holidays_while_crypto_continues(self):
        self.now = datetime(2026, 11, 26, 12, tzinfo=UTC)
        set_enabled(self.client, "1")
        self.create()
        self.create(instrumentId=COIN)
        for self.now in (datetime(2026, 11, 27, 18, tzinfo=UTC), datetime(2026, 12, 25, 16, tzinfo=UTC)):
            with self.subTest(at=self.now):
                self.provider.latest_quote.return_value = tick(120, self.now, "coinbase")
                result = self.check()
                self.assertEqual((result["closed"], result["checked"]), (1, 1))
        self.assertTrue(all(call.args[0].id == COIN for call in self.provider.latest_quote.call_args_list))
        self.assertEqual(len(self.center()["history"]), 1)

    def test_quote_from_before_open_is_rejected_even_if_recent(self):
        self.now = OPEN.replace(hour=14, minute=30, second=4)
        set_enabled(self.client, "1")
        self.create()
        self.provider.latest_quote.return_value = tick(108, self.now - timedelta(seconds=5))
        self.assertEqual(self.check()["unavailable"], 1)
        self.assertEqual(self.center()["history"], [])

    def test_one_failed_provider_does_not_block_other_symbols(self):
        def read(item):
            if item.id == STOCK:
                raise TimeoutError
            return tick(120, source="coinbase")

        set_enabled(self.client, "1")
        self.create()
        self.create(instrumentId=COIN)
        self.provider.latest_quote.side_effect = read
        with self.assertLogs("backend.research_quote_alerts", "WARNING"):
            result = self.check()
        self.assertEqual((result["checked"], result["triggered"], result["unavailable"]), (1, 1, 1))
        self.assertEqual(self.center()["history"][0]["instrumentId"], COIN)


class QuoteAlertLifecycleTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "archive.sqlite3"
        self.app = create_app(DemoUsEquityProvider(), research_store=ResearchStore(self.path))
        self.engine = self.app.state.research
        self.addCleanup(self.engine.store.close)
        self.engine.now = lambda: OPEN
        self.monitor = self.engine.quote_alerts

    def enable(self):
        self.engine.save_integrations(IntegrationEdit(revision=self.engine.integration_settings().revision,
                                                      changes={"quoteAlertsEnabled": "1"}))
        return save_alert(self.engine.store, AlertDraft(**RULE), "AAPL · 最新价 ≥ 100 USD", OPEN)

    async def test_one_check_at_a_time_and_pause_during_network_read_wins(self):
        rule = self.enable()
        started = asyncio.Event()
        done = asyncio.Event()

        async def read(_):
            started.set()
            await done.wait()
            return tick(101)

        self.monitor.read = read
        pending = asyncio.create_task(self.monitor.check())
        await asyncio.wait_for(started.wait(), 2)
        self.assertIsNone(await self.monitor.check())
        switch_alert(self.engine.store, rule.id, False, allow_quotes=True)
        done.set()
        checked = await asyncio.wait_for(pending, 2)
        self.assertEqual((checked.checked, checked.triggered), (0, 0))
        with self.engine.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM research_alert_hit").fetchone()[0], 0)

    async def test_disable_or_remove_during_fetch_and_service_cancellation(self):
        rule = self.enable()

        async def disable(_):
            self.engine.save_integrations(IntegrationEdit(revision=self.engine.integration_settings().revision,
                                                          changes={"quoteAlertsEnabled": "0"}))
            return tick(105)

        self.monitor.read = disable
        self.assertEqual((await self.monitor.check()).triggered, 0)
        self.assertFalse(self.monitor.enabled)
        other = self.enable()

        async def remove(_):
            remove_alert(self.engine.store, other.id)
            remove_alert(self.engine.store, rule.id)
            return tick(106)

        self.monitor.read = remove
        self.assertEqual((await self.monitor.check()).triggered, 0)
        self.enable()
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def wait(_):
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        self.monitor.read = wait
        async with self.engine.schedule(Mock()):
            await asyncio.wait_for(started.wait(), 2)
        self.assertTrue(stopped.is_set())

    async def test_restart_retains_last_observation_and_a_report_cannot_rearm_the_rule(self):
        self.enable()

        async def read(_):
            return tick(101)

        self.monitor.read = read
        self.assertEqual((await self.monitor.check()).triggered, 1)
        with self.engine.store.connect() as db:
            evaluate_alerts(db, Mock(marks=[], evidence=[], createdAt=OPEN + timedelta(seconds=1)), {})
        other = create_app(DemoUsEquityProvider(), research_store=ResearchStore(self.path)).state.research
        self.addCleanup(other.store.close)
        other.now = lambda: OPEN + timedelta(seconds=2)
        other.quote_alerts.read = read
        self.assertTrue(other.quote_alerts.enabled)
        self.assertEqual((await other.quote_alerts.check()).unchanged, 1)
        result = alerts(other.store, False, None, quote_enabled=True)
        self.assertEqual(result.rules[0].lastStatus, "matched")
        self.assertEqual(result.rules[0].lastQuoteAt, OPEN)
        self.assertEqual(len(result.history), 1)

    async def test_demo_cannot_contact_a_live_quote_reader_even_if_switch_is_stored(self):
        self.enable()
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True):
            demo = create_app(DemoUsEquityProvider(), research_store=ResearchStore(self.path)).state.research
            self.addCleanup(demo.store.close)
            self.assertFalse(demo.quote_alerts.enabled)
            self.assertIsNone(await demo.quote_alerts.check())
