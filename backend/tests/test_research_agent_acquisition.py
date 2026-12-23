"""Exercise public collection, host-owned provenance and closed-loop recovery offline."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
import os
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend import research_autonomy as auto
from backend.market import equity_calendar
from backend.research_agent_acquisition import Acquisition
from backend.research_agent_archive import valid_finding
from backend.research_agent_feeds import FeedCooldown, PublicFeeds, bls, broad_dollar, kraken, nasdaq
from backend.research_agent_source_check import task_packet
from backend.tests import test_research_agent_news as news
from backend.tests.test_research_autonomy import call, final
from scripts.check_research_archive import check_sources, source_rows

ASSET = news.ASSET


class AcquisitionTest(TestCase):
    publish = news.ArchivedAgentNewsTest.publish
    execute = news.ArchivedAgentNewsTest.execute
    scan = news.ArchivedAgentNewsTest.scan
    story = news.ArchivedAgentNewsTest.story

    def setUp(self):
        news.ArchivedAgentNewsTest.setUp(self)
        os.environ["RICHMAN_DATA_MODE"] = "live"
        self.engine.now = lambda: self.now
        self.engine.instruments = {ASSET: self.snapshot.instrument}
        self.engine.feed_preferences = None
        self.engine.overview_from = None
        self.engine._watched_assets = lambda: [ASSET]
        self.collector = self.engine.acquisition = Acquisition(self.engine, self)
        self.requests = []
        self.bars = self.snapshot.bars
        self.story()

    def prices(self, topic, source, day):
        self.requests.append((topic, source, day))
        return self.bars

    def test_concurrent_capture_replay_and_tamper(self):
        task, = self.scan()
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(lambda _: self.collector.scan(), range(3)))
        check, = auto.status(self.engine, self.now).sourceChecks
        self.assertEqual((check.state, check.alternate, check.gap), ("matched", "nasdaq", "history"))
        self.assertEqual(len(self.requests), 1)
        done = self.execute(task)
        self.assertEqual([s.tool for s in done.steps], ["verify_source", "external_window"])
        self.assertTrue(valid_finding(done))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(task_packet(done).check.checkedAt, self.now)
        self.assertNotIn("reportId", self.model.requests[-1]["sourceCheck"])
        self.assertEqual(self.store.report(self.report.id), self.report)
        with self.store.connect() as db:
            self.assertGreaterEqual(check_sources(done, *source_rows(self.store, self.report.id), db=db), 3)
            db.execute("DELETE FROM research_agent_source")
            with self.assertRaises(ValueError):
                check_sources(done, *source_rows(self.store, self.report.id), db=db)
        corrupt = done.model_copy(deep=True)
        corrupt.steps[0].output["packet"]["closes"][0][1] += 1
        self.assertFalse(valid_finding(corrupt))
        corrupt = done.model_copy(deep=True)
        corrupt.steps[0].requestedBy = "model"
        self.assertFalse(valid_finding(corrupt))
        done.evidence[-1].observedAt += timedelta(hours=1)
        self.assertFalse(valid_finding(done))

    def test_model_can_request_another_window_but_not_a_url(self):
        class RequestWindow(news.NewsReader):
            async def complete_json(model, system, payload):
                model.requests.append(payload)
                outputs = payload["toolResults"]
                if len(outputs) == 1:
                    return json.dumps(call("external_window", sessions=1))
                return json.dumps(final([payload["triggerRefs"][0], outputs[-1]["evidenceRefs"][0]],
                                        verdict="inconclusive", watch="news", review=bool(payload.get("draft"))))

        self.model = self.engine.local_model = RequestWindow()
        sessions = equity_calendar(2025).sessions_in_range("2025-10-01", "2025-11-28")[-6:]
        self.bars = [self.bars[0].model_copy(update={"sessionDate": day.date()}) for day in sessions[:-2]] + self.bars
        job, = self.scan()
        done = self.execute(job)
        self.assertEqual([(s.requestedBy, s.arguments) for s in done.steps if s.tool == "external_window"],
                         [("system", {"sessions": 5}), ("model", {"sessions": 1})])
        self.assertTrue(valid_finding(done))
        tool, = [t for t in self.model.requests[0]["tools"] if t["name"] == "external_window"]
        self.assertEqual(set(tool["inputSchema"]["properties"]), {"sessions"})
        self.assertEqual(len(self.requests), 1)
        packet = task_packet(done)
        day = sessions[1].date()
        packet.reference[day] = 50
        packet.check.comparedSessions += 1
        packet.check.divergentDates = [day]
        self.assertTrue(packet.validate_for(self.report.evidence[0], ASSET, self.report.id))
        self.assertTrue(packet.window(1))
        self.assertFalse(packet.window(5))

    def test_conflict_stops_before_inference_and_recovers_once(self):
        task, = self.scan()
        self.bars = [self.bars[0], self.bars[-1].model_copy(update={"close": 190, "high": 190})]
        before = len(self.model.requests)
        blocked = self.execute(task, "needs_review")
        self.assertTrue(blocked.waitingForEvidence)
        self.assertFalse(blocked.modelCalls)
        self.assertEqual(len(self.model.requests), before)
        self.assertFalse(self.scan())
        self.bars = self.snapshot.bars
        self.collector.scan()
        self.assertEqual(len(self.requests), 1)
        self.now += timedelta(minutes=16)
        with patch.object(self, "prices", side_effect=TimeoutError):
            self.collector.scan()
        self.assertEqual(auto.status(self.engine, self.now).sourceChecks[0].state, "conflict")
        self.assertFalse(self.scan())
        self.now += timedelta(minutes=16)
        self.collector.scan()
        self.assertEqual(len(self.requests), 2)
        retried, = self.scan()
        self.assertEqual(retried.id, task.id)
        self.assertFalse(self.scan())
        self.execute(retried)
        self.assertFalse(self.scan())

    def test_unavailable_does_not_certify_another_source(self):
        task, = self.scan()
        error = httpx.HTTPStatusError("secret", request=httpx.Request("GET", "https://example.invalid"),
                                      response=httpx.Response(403))
        with patch.object(self, "prices", side_effect=error):
            done = self.execute(task)
        check = task_packet(done).check
        self.assertEqual((check.state, check.reason, check.alternate), ("unavailable", "denied", None))
        self.assertNotIn("secret", done.model_dump_json())
        self.assertIn("单源", "".join(done.limitations))
        self.assertNotIn("external_window", [s.tool for s in done.steps])
        done.reading.summary[0].text = "已通过多信源交叉验证。"
        self.assertFalse(valid_finding(done))

    def test_pause_opt_out_private_scope_and_demo(self):
        with patch.dict(os.environ, RICHMAN_AGENT_EXTERNAL="0"):
            self.collector.scan()
        with patch.dict(os.environ, RICHMAN_DATA_MODE="demo"):
            self.collector.scan()
        with patch.object(self.engine, "_watched_assets", return_value=[]):
            self.collector.scan()
        with self.store.connect() as db:
            db.execute("UPDATE research_agent_control SET paused=1")
        self.collector.scan()
        self.assertFalse(self.requests)

    def test_whole_series_repair_and_mismatched_close(self):
        sessions = equity_calendar(2025).sessions_in_range("2025-08-01", "2025-11-28")[-61:]
        self.bars = [self.bars[-1].model_copy(update={"sessionDate": d.date()}) for d in sessions]
        self.bars[-2] = self.snapshot.bars[0]
        snapshots = {ASSET: self.snapshot}
        self.assertTrue(self.collector.repair([ASSET], snapshots))
        self.assertEqual(snapshots[ASSET].marketMeta.source, "nasdaq")
        self.assertEqual(len(snapshots[ASSET].bars), 61)
        self.assertNotEqual(snapshots[ASSET].snapshotId, self.snapshot.snapshotId)
        self.bars[-1] = self.bars[-1].model_copy(update={"close": 201})
        snapshots = {ASSET: self.snapshot}
        self.assertFalse(self.collector.repair([ASSET], snapshots))
        self.assertIs(snapshots[ASSET], self.snapshot)

    def test_h10_date_unit_year_and_missing_release(self):
        html = b'''<div>Release Date: January 05, 2026</div><table class="statistics">
        <th id="a3">Dec. 29</th><th id="a4">Dec. 30</th><th id="a5">Dec. 31</th>
        <th id="a6">Jan. 1</th><th id="a7">Jan. 2</th>
        <tr><th id="r1">1) BROAD</th><td id="a2">JAN06=100</td>
        <td headers="a5 a1 r1">101.0101</td></tr></table>'''
        day = date(2025, 12, 31)
        self.assertEqual(broad_dollar(html, day), 101.0101)
        with self.assertRaises(KeyError):
            broad_dollar(html, day.replace(year=2024))
        with self.assertRaises(ValueError):
            broad_dollar(html.replace(b"JAN06", b"JAN16"), day)

    def test_cooldown_preserves_failure_and_blocked_source_is_not_hit_twice(self):
        calls = []
        def denied(url):
            calls.append(url)
            raise httpx.HTTPStatusError("denied", request=httpx.Request("GET", url), response=httpx.Response(403))
        feeds = PublicFeeds(self.engine, denied)
        with self.assertRaises(httpx.HTTPStatusError):
            feeds.macro("CPIAUCSL", self.now.date())
        with self.assertRaisesRegex(FeedCooldown, "denied"):
            feeds.macro("UNRATE", self.now.date())
        self.assertEqual(len(calls), 1)

    def test_wrong_series_and_unclosed_utc_interval(self):
        with self.assertRaises(ValueError):
            nasdaq(b'{"data":{"symbol":"XX"}}', "MU")
        with self.assertRaises(ValueError):
            bls(b'{"status":"REQUEST_SUCCEEDED","Results":{"series":[{"seriesID":"XX"}]}}',
                "LNS14000000", news.NOW.date().replace(day=1))
        row = [0, 99, 105, 97, 104, 0, "1", 0]
        data = {"error": [], "result": {"XXBTZUSD": [row, [86400, *row[1:]]], "last": 0}}
        raw = json.dumps(data).encode()
        self.assertEqual(len(kraken(raw, "BTC")), 1)
        with self.assertRaises(ValueError):
            kraken(raw, "ETH")
        feeds = PublicFeeds(self.engine, lambda _: self.fail("invalid host"))
        with self.assertRaises(ValueError):
            feeds.prices(ASSET, "https://example.invalid", self.now.date())
