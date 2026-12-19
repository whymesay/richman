"""Local cap changes share a transaction boundary with data and CLI accounting."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_backup import _copy_archive
from backend.research_claude import ClaudeConfig, ClaudeError, analyze, budget
from backend.research_limits import read_limits
from backend.research_public import PublicBatch, _Meter, _QuotaReached, public_usage
from backend.research_public_check import check
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG, FACT, HEADERS, NOW, PACKET, ROOT, result


class ArchiveLimitsTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_AUTO": "0", "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_PUBLIC_REQUESTS_PER_MONTH": "50",
        }, clear=True))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.store = ResearchStore(self.folder / "public.sqlite3")
        self.private = ResearchStore(self.folder / "personal.sqlite3")
        self.addCleanup(self.store.close)
        self.addCleanup(self.private.close)
        app = create_app(provider=DemoUsEquityProvider(), research_store=self.private)
        app.state.research.public_store = self.store
        app.state.research.now = lambda: NOW
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)))
        self.enterContext(patch.object(ClaudeConfig, "from_env", return_value=CONFIG))
        self.invoke = self.enterContext(patch("backend.research_claude._invoke", return_value=result()))
        self.fetch = self.enterContext(patch("backend.research_public.fetch_public",
                                             return_value=PublicBatch(facts=[FACT], fingerprint="v1")))
        self.initial = self.get("/limits")

    def get(self, path):
        reply = self.client.get(ROOT + path).raise_for_status()
        self.assertEqual(reply.headers["Cache-Control"], "no-store")
        return reply.json()

    def save(self, prior=None, **changes):
        view = prior or self.initial
        return self.client.put(ROOT + "/limits", headers=HEADERS, json={
            "revision": view["revision"], "limits": {**view["limits"], **changes},
        })

    def test_explicit_limits_cannot_raise_server_caps_and_reset_keeps_accounting(self):
        self.assertEqual(self.initial["effective"], self.initial["server"])
        self.assertNotIn("secret-token", str(self.initial))
        self.assertEqual(self.save(**{}).json(), self.initial)
        saved = self.save(dailyRequests=1000, monthlyRequests=3, dailyMicros=300000, monthlyMicros=110000).json()
        self.assertEqual(saved["effective"], {"dailyRequests": 24, "monthlyRequests": 3, "callMicros": 100000, "dailyMicros": 200000,
                                              "monthlyMicros": 110000})
        meter = _Meter(self.store, "treasury", NOW)
        meter.before_request(httpx.Request("GET", "https://example.org"))
        report = analyze(self.store, CONFIG, PACKET, NOW)
        paused = self.save(saved, dailyRequests=0, dailyMicros=0).json()
        self.assertEqual(public_usage(self.store, "fred", NOW).remaining, 0)
        with self.assertRaises(_QuotaReached):
            _Meter(self.store, "fred", NOW).before_request(None)
        self.assertEqual(analyze(self.store, CONFIG, PACKET, NOW).id, report.id)
        self.invoke.assert_called_once()
        self.assertEqual(self.get("/board")["plan"]["remainingCalls"], 0)
        self.assertEqual(self.get("/board")["plan"]["remainingRequests"], 0)
        self.save(paused, **self.initial["limits"]).raise_for_status()
        view = self.get("/preview")
        self.assertEqual(view["publicUsage"]["requestsToday"], 1)
        self.assertEqual(view["budget"]["reservedUsd"], .1)
        self.assertEqual(self.get("/limits")["effective"], self.initial["server"])
        with self.private.connect() as db:
            self.assertEqual(read_limits(db).revision, self.initial["revision"])

    def test_concurrent_changes_stale_tabs_and_precharge_race(self):
        self.client.post(ROOT + "/refresh", json={}, headers=HEADERS).raise_for_status()
        first = self.get("/preview")
        fred = self.get("/preview?focus=inflation")
        board = next(s for s in self.get("/board")["plan"]["sources"] if s["provider"] == "tips")
        with ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(lambda value: self.save(monthlyRequests=value), range(6, 12)))
        self.assertEqual(sorted(item.status_code for item in responses), [200] + [409]*5)
        self.assertEqual(self.save(dailyRequests=5).json()["detail"], "claude_limits_changed")
        for endpoint, payload in [("/analyze", {"packetId": first["packetId"]}),
                                  ("/refresh", {"focus": "inflation", "refreshId": fred["refreshId"]}),
                                  ("/board/refresh", {"provider": "tips", "refreshId": board["refreshId"]})]:
            self.assertEqual(self.client.post(ROOT + endpoint, json=payload, headers=HEADERS).status_code, 409)
        with self.assertRaisesRegex(ClaudeError, "claude_packet_changed"):
            analyze(self.store, CONFIG, PACKET, NOW, consent_id=first["packetId"])
        self.invoke.assert_not_called()
        self.fetch.assert_called_once()
        current = self.get("/preview")
        self.client.post(ROOT + "/analyze", headers=HEADERS, json={"packetId": current["packetId"]}).raise_for_status()
        self.invoke.assert_called_once()

    def test_month_rollover_backup_and_disabled_model(self):
        saved = self.save(monthlyRequests=1, monthlyMicros=99999).raise_for_status().json()
        _Meter(self.store, "tips", NOW).before_request(None)
        with self.assertRaisesRegex(ClaudeError, "claude_monthly_limit"):
            analyze(self.store, CONFIG, PACKET, NOW)
        self.invoke.assert_not_called()
        backup = self.folder / "copy.sqlite3"
        _copy_archive(self.store.path, backup, public_only=True)
        copy = ResearchStore(backup, read_only=True)
        self.addCleanup(copy.close)
        self.assertEqual(public_usage(copy, "fred", NOW + timedelta(days=1)).remaining, 0)
        self.assertEqual(public_usage(copy, "fred", NOW + timedelta(days=20)).remaining, 1)
        with copy.connect() as db:
            self.assertEqual(read_limits(db).revision, saved["revision"])
            self.assertEqual(budget(db, CONFIG, NOW).month.limitUsd, .099999)

    def test_invalid_local_settings_do_not_open_either_spending_path(self):
        self.save(monthlyMicros=2).raise_for_status()
        with self.store.connect() as db:
            db.execute("UPDATE public_budget_limits SET settings='{}'")
        self.assertEqual(self.client.get(ROOT + "/limits").status_code, 409)
        self.assertEqual(self.save().status_code, 409)
        self.assertEqual(check(self.store.path, CONFIG, NOW)["status"], "invalid_usage")
        view = self.get("/preview")
        self.assertFalse(view["refreshable"] or view["publicUsage"]["ledgerValid"] or view["budget"]["ledgerValid"])
        with self.assertRaisesRegex(ClaudeError, "claude_archive_invalid"):
            analyze(self.store, CONFIG, PACKET, NOW)
        with self.assertRaises(_QuotaReached):
            _Meter(self.store, "fred", NOW).before_request(None)
        self.invoke.assert_not_called()
        self.fetch.assert_not_called()

    def test_local_only_strict_fields_and_demo_isolation(self):
        self.assertEqual(self.client.put(ROOT + "/limits", json={}).status_code, 403)
        self.assertEqual(self.client.put(ROOT + "/limits", headers=HEADERS, json=self.initial).status_code, 422)
        for bad in (-1, True, 0.5, "20", 1001):
            self.assertEqual(self.save(dailyRequests=bad).status_code, 422)
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            self.assertEqual(self.save().status_code, 403)
            self.assertEqual(self.client.get(ROOT + "/limits").status_code, 403)
        with patch.object(self.store, "read_only", True):
            self.assertFalse(self.get("/limits")["editable"])
            self.assertEqual(self.save().status_code, 403)
        self.assertEqual(self.initial, self.get("/limits"))
