from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.integrations import IntegrationEdit
from backend.research_claude import ClaudeConfig, ClaudeError
from backend.research_grid import confirmed_normal
from backend.research_public import public_usage
from backend.research_radar import _merge, tick
from backend.research_radar_feeds import (Digest, FEEDS, Headline, _store, clean_url, parse_titles,
                                         read_document, sources)
from backend.research_radar_signals import Lead, electricity, news
from backend.research_radar_store import acquire, count, policy, release, update_policy
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG, result
from backend.tests.test_research_grid import HOUR, NOW, load_signal, series

BASE = "/api/v1/research/radar"
HEADERS = {"X-Richman-Action": "research"}
PRIVATE = "private-note-DO-NOT-FORWARD"
START = NOW - HOUR * 8


def answer():
    payload = result()
    payload["structured_output"]["observation"] = {"text": "存在负荷偏差。", "refs": ["E9", "E10", "E12"]}
    return payload


def response_body(end=START, readings=None):
    rows = [dict(period=time.strftime("%Y-%m-%dT%H"), type=kind, respondent="PJM",
                 value=str(value), **{"value-units": "megawatthours"})
            for time, values in (readings or series(end=end)).items() for kind, value in values.items()]
    return json.dumps({"response": {"data": rows}}).encode()


class RadarTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "RICHMAN_DATA_MODE": "live",
        }, clear=True))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = ResearchStore(self.root / "public.sqlite3")
        self.addCleanup(self.store.close)
        self.clock = START
        self.invoke = self.enterContext(patch("backend.research_claude._invoke", return_value=answer()))
        self.enterContext(patch.object(ClaudeConfig, "from_settings", return_value=CONFIG))
        self.limits(dailyRequests=0)

    def only_grid(self):
        # Isolate tests of a specific provider from automatic source ranking.
        from backend.research_radar_feeds import NAMES
        self.enterContext(patch("backend.research_radar_feeds.NAMES", {"grid": NAMES["grid"]}))
        self.limits(gridHours=4)

    def limits(self, **fields):
        with self.store.connect() as db:
            current = policy(db)
        return update_policy(self.store, current.model_copy(update=fields))

    def grid(self, hours=6, delta=-9):
        # The scan and the latest EIA observation need not coincide.
        readings = series(hours, delta, self.clock.replace(minute=0, second=0, microsecond=0))
        signal = load_signal(readings, self.clock)
        with self.store.connect() as db:
            _store(db, "grid", self.clock, "ok", 4 * HOUR, Digest(
                grid=signal, gridRecovered=confirmed_normal(readings, signal)))
        return signal

    def tick(self, **kwargs):
        return tick(self.store, lambda: self.clock, **kwargs)

    def client(self, live=False):
        app = create_app(provider=DemoUsEquityProvider(), public_research_store=self.store,
                         research_store=ResearchStore(self.root / "personal.sqlite3"))
        engine = app.state.research
        engine.now = lambda: self.clock
        engine.radar_enabled = live
        session = self.enterContext(TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 5980)))
        engine.radar_enabled = True
        return session

    def test_home_pulse_uses_scheduler_observations_and_expires_stale_gateway_status(self):
        client = self.client()
        self.assertEqual(client.get(BASE+"/inbox").json()["pulse"]["state"], "starting")
        with patch("backend.research_radar.gateway_reachable", side_effect=[False, False, True]) as probe:
            self.tick()
            initial = client.get(BASE+"/inbox").json()["pulse"]
            self.assertEqual(initial["state"], "monitoring")
            self.assertFalse(initial["gatewayReachable"])
            self.assertEqual(initial["sharedCalls"], 0)
            self.clock += timedelta(minutes=1)
            self.tick()
            self.assertEqual(client.get(BASE+"/inbox").json()["pulse"]["gatewaySince"], initial["gatewaySince"])
            self.clock += timedelta(minutes=1)
            self.tick()
            current = client.get(BASE+"/inbox").json()["pulse"]
            self.assertTrue(current["gatewayReachable"])
            self.assertNotEqual(current["gatewaySince"], initial["gatewaySince"])
            self.clock += timedelta(minutes=6)
            delayed = client.get(BASE+"/inbox").json()["pulse"]
            self.assertEqual(delayed["state"], "late")
            self.assertIsNone(delayed["gatewayReachable"])
            self.assertEqual(probe.call_count, 3)
        self.invoke.assert_not_called()

    def test_scan_cursor_tracks_live_steps_with_the_same_timestamp_without_dispatching(self):
        client = self.client()

        def read():
            result = client.get(BASE+"/scan-version").json()
            self.assertEqual(set(result), {"scanVersion"})
            self.assertRegex(result["scanVersion"], "^[a-f0-9]{32}$")
            return result["scanVersion"]

        initial = client.get(BASE).json()["scanVersion"]
        self.assertEqual(read(), initial)
        token = acquire(self.store, self.clock)
        busy = read()
        self.assertNotEqual(initial, busy)
        with self.store.connect() as db:
            db.execute("INSERT INTO radar_agent_run(id,event,started,mode) VALUES(?,?,?,?)",
                       ("r", "e", self.clock.isoformat(), "automatic"))
        started = read()
        with self.store.connect() as db:
            db.execute("INSERT INTO radar_agent_log VALUES(?,?,?,?,?,?,?)",
                       ("r", 1, self.clock.isoformat(), "evidence", "funding", "pending", 0))
        pending = read()
        self.assertEqual(read(), pending)
        with self.store.connect() as db:
            db.execute("UPDATE radar_agent_log SET outcome='snapshot',amount=2")
        done = read()
        release(self.store, self.clock, token)
        ended = read()
        self.assertEqual(len({initial, busy, started, pending, done, ended}), 6)
        self.assertEqual(client.get(BASE).json()["scanVersion"], ended)
        self.invoke.assert_not_called()

    def test_activity_get_does_not_run_a_due_source_or_model(self):
        self.only_grid()
        client = self.client()
        self.limits(dailyRequests=1, dailyCalls=0)
        first = client.get(BASE).json()
        self.assertEqual(first["activity"]["nextReason"], "ready")
        self.assertEqual(first["activity"]["scans"], 0)
        self.assertEqual(first["usage"]["requests"], 0)
        self.tick(transport=httpx.MockTransport(lambda req: httpx.Response(
            200, stream=httpx.ByteStream(response_body()))))
        after = client.get(BASE).json()
        log = after["activity"]
        self.assertEqual(log["nextReason"], "limit")
        self.assertEqual((log["lastHour"], log["scans"], log["issues"]), (1, 1, 0))
        self.assertEqual(log["recent"][0]["source"], first["activity"]["nextSource"])
        self.assertEqual(log["recent"][0]["outcome"], "ok")
        self.assertEqual(after["usage"]["requests"], 1)
        self.clock += timedelta(minutes=2)
        self.assertEqual(client.get(BASE).json()["activity"], log)
        self.invoke.assert_not_called()

    def test_mac_notifications_opt_in_no_backfill_and_no_feed_text(self):
        client = self.client()
        self.enterContext(patch("backend.research_radar_api.desktop_available", return_value=True))
        self.enterContext(patch("backend.research_radar_desktop.available", return_value=True))
        submit = self.enterContext(patch("backend.research_radar_desktop._submit", return_value=True))
        self.limits(dailyCalls=0)
        self.grid()
        self.tick()
        prior = client.get(BASE).json()
        self.assertEqual(prior["policy"]["desktop"], "off")
        self.assertFalse(client.get(BASE+"/inbox").json()["systemNotifications"])
        submit.assert_not_called()
        change = {**prior["policy"], "desktop": "summary"}
        self.assertEqual(client.post(BASE+"/policy", headers=HEADERS, json=change).status_code, 200)
        self.clock += timedelta(minutes=1)
        self.tick()
        submit.assert_not_called()
        self.clock += HOUR
        self.grid(delta=10)
        self.tick()
        submit.assert_called_once_with("PJM 用电 · 机会线索")
        self.assertTrue(client.get(BASE+"/inbox").json()["systemNotifications"])
        self.assertEqual(client.get(BASE).json()["desktopStatus"]["state"], "submitted")
        self.clock += timedelta(minutes=7)
        self.tick()
        self.assertEqual(submit.call_count, 1)
        self.invoke.assert_not_called()

    def test_private_mode_hold_and_acknowledge_on_notification_failure(self):
        self.enterContext(patch("backend.research_radar_desktop.available", return_value=True))
        submit = self.enterContext(patch("backend.research_radar_desktop._submit", return_value=False))
        self.limits(dailyCalls=0)
        with self.store.connect() as db:
            change = policy(db).model_copy(update={"desktop": "private"})
        update_policy(self.store, change, self.clock - HOUR)
        self.grid()
        self.tick()
        submit.assert_called_once_with("有新的重点预警，请查看本机收件箱。")
        client = self.client()
        self.assertFalse(client.get(BASE+"/inbox").json()["systemNotifications"])
        self.assertEqual(client.get(BASE).json()["desktopStatus"]["state"], "failed")
        self.clock += timedelta(minutes=2)
        self.grid(delta=10)
        self.tick()
        self.assertEqual(submit.call_count, 1)
        with self.store.connect() as db:
            db.execute("UPDATE radar_event SET seen=?", (self.clock.isoformat(),))
        self.clock += timedelta(minutes=4)
        self.tick()
        self.assertEqual(submit.call_count, 1)
        self.invoke.assert_not_called()

    def test_unsupported_desktop_opt_in_rejected_without_changing_policy(self):
        client = self.client()
        prior = client.get(BASE).json()["policy"]
        with patch("backend.research_radar_api.desktop_available", return_value=False):
            response = client.post(BASE+"/policy", headers=HEADERS, json={**prior, "desktop": "summary"})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"], "radar_desktop_unavailable")
        self.assertEqual(client.get(BASE).json()["policy"], prior)

    def test_lifespan_automatic_once_with_no_page_open(self):
        self.grid()
        called = Event()
        def invoke(config, prompt):
            called.set()
            return answer()
        self.invoke.side_effect = invoke
        app = create_app(provider=DemoUsEquityProvider(), public_research_store=self.store,
                         research_store=ResearchStore(self.root / "personal.sqlite3"))
        engine = app.state.research
        engine.save_integrations(IntegrationEdit(revision=engine.integration_settings().revision,
                                                 changes={"radarEnabled": "1"}))
        engine.now = lambda: self.clock
        with TestClient(app):
            self.assertTrue(called.wait(4))
        self.assertEqual(self.invoke.call_count, 1)

    def test_atomic_worker_claim_restart_and_coalescing(self):
        self.grid()
        with ThreadPoolExecutor(max_workers=6) as executor:
            outcomes = list(executor.map(lambda _: self.tick(), range(6)))
        self.assertEqual(outcomes.count("ready"), 1)
        self.clock += HOUR
        self.grid(delta=-11)
        reopened = ResearchStore(self.store.path)
        self.addCleanup(reopened.close)
        tick(reopened, lambda: self.clock)
        with self.store.connect() as db:
            rows = db.execute("SELECT payload,model_state,valid_until FROM radar_event").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertIn("-9.00%", Lead.model_validate_json(rows[0][0]).observation)
            self.assertEqual(rows[0][1:], ("ready", (self.clock + 5 * HOUR).isoformat()))
            self.assertEqual(count(db, self.clock, "model"), 1)
        self.invoke.assert_called_once()

    def test_damaged_open_event_isolated_without_losing_the_next_warning(self):
        session = self.client()
        self.grid(hours=3)
        self.tick()
        with self.store.connect() as db:
            db.execute("UPDATE radar_event SET payload='{'")
        self.clock += HOUR
        self.grid()
        self.assertEqual(self.tick(), "ready")
        self.invoke.assert_called_once()
        for route in (BASE, BASE + "/inbox"):
            body = session.get(route).json()
            self.assertEqual(body["unread"], 1)
            self.assertEqual(len(body.get("events", body.get("latest"))), 1)
        data = session.get(BASE).json()
        self.assertEqual(data["issue"], "archive")
        self.assertEqual(data["events"][0]["modelState"], "ready")
        self.assertIsNone(data["events"][0]["linkedStep"])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT payload FROM radar_event WHERE reason='invalid'").fetchone(), ("{",))

    def test_mismatched_open_key_cannot_authorize_a_model_or_notice(self):
        session = self.client()
        self.limits(dailyCalls=0)
        self.grid()
        self.tick()
        with self.store.connect() as db:
            db.execute("UPDATE radar_event SET payload=json_set(payload,'$.title','wrong title')")
        self.clock += timedelta(minutes=2)
        self.limits(dailyCalls=1)
        self.tick()
        self.assertEqual(session.get(BASE).json()["events"], [])
        self.assertEqual(session.get(BASE + "/inbox").json()["latest"], [])
        self.invoke.assert_not_called()

    def test_one_quiet_window_is_not_a_confirmed_recovery(self):
        self.grid()
        self.tick()
        self.clock += HOUR * 3
        readings = series(6, -9, self.clock)
        for hour in range(3):
            readings[self.clock - hour * HOUR]["D"] = 100000
        signal = load_signal(readings, self.clock)
        self.assertEqual(signal.state, "normal")
        self.assertFalse(confirmed_normal(readings, signal))
        with self.store.connect() as db:
            _store(db, "grid", self.clock, "ok", 4 * HOUR, Digest(grid=signal))
        self.tick()
        self.assertIsNone(self.client().get(BASE).json()["events"][0]["closedAt"])
        self.clock += HOUR
        self.grid(hours=0)
        self.tick()
        self.assertEqual(self.client().get(BASE).json()["events"][0]["reason"], "normal")

    def test_recovery_upgrade_and_frozen_evidence(self):
        self.grid(hours=3)
        self.tick()
        self.invoke.assert_not_called()
        self.clock += 3 * HOUR
        self.grid()
        self.tick()
        self.clock += 3 * HOUR
        self.grid(hours=0)
        self.tick()
        client = self.client()
        events = client.get(BASE).json()["events"]
        self.assertEqual([e["reason"] for e in events], ["normal", "escalated"])
        for item, other in (events, events[::-1]):
            self.assertEqual(item["linkedStep"]["id"], other["id"])
            self.assertEqual(item["linkedStep"]["observation"], other["lead"]["observation"])
            self.assertEqual(item["linkedStep"]["level"], other["lead"]["level"])
        only = client.get(BASE+"?filter=reports").json()["events"]
        self.assertEqual(len(only), 1)
        self.assertEqual(only[0]["linkedStep"]["id"], events[1]["id"])
        first = events[0]
        self.assertEqual(first["result"]["model"], "vendor/actual-model")
        self.assertEqual(first["lead"]["packet"]["facts"][8]["value"], 546000)
        archive = client.get("/api/v1/research/claude/history/" + first["result"]["id"])
        self.assertEqual(archive.status_code, 200)
        self.assertEqual(archive.json()["packet"], first["lead"]["packet"])
        self.assertEqual(archive.json()["radarEventId"], first["id"])
        review = client.get("/api/v1/research/claude/review").raise_for_status().json()
        self.assertEqual(review[0]["radarEventId"], first["id"])
        self.assertEqual(client.get("/api/v1/research/claude/preview?focus=grid").status_code, 422)
        self.invoke.assert_called_once()

    def test_opposite_direction_is_not_an_escalation(self):
        self.grid(hours=3)
        self.tick()
        self.clock += 3 * HOUR
        self.grid(delta=9)
        self.tick()
        items = self.client().get(BASE).json()["events"]
        self.assertEqual([i["reason"] for i in items], [None, "superseded"])
        self.assertTrue(all(i["linkedStep"] is None for i in items))

    def test_gateway_only_and_zero_caps(self):
        self.grid()
        self.tick(config=replace(CONFIG, profile="direct"))
        self.clock += HOUR
        self.limits(dailyCalls=0)
        self.tick()
        self.clock += HOUR
        self.limits(dailyCalls=1, paused=True)
        self.tick()
        self.invoke.assert_not_called()
        self.limits(paused=False)
        self.tick()
        self.invoke.assert_called_once()

    def test_failed_call_never_retried(self):
        self.grid()
        self.invoke.side_effect = ClaudeError("claude_timeout")
        self.assertEqual(self.tick(), "failed")
        self.clock += HOUR
        self.limits(dailyCalls=2)
        self.tick()
        self.invoke.assert_called_once()
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT model_state FROM radar_event").fetchone(), ("failed",))
            self.assertEqual(count(db, START, "model"), 1)

    def test_cache_reuse_zero_debit_and_no_pii_or_news(self):
        signal = self.grid()
        with self.store.connect() as db:
            story = Headline(title="PJM capacity " + PRIVATE, url="https://www.eia.gov/item", at=START, updatedOnly=False)
            _store(db, "eia", START, "ok", HOUR, Digest(headlines=[story]))
        self.tick(aihot_enabled=True)
        prompt = self.invoke.call_args.args[1]
        self.assertNotIn(PRIVATE, prompt)
        self.assertNotIn("https", prompt)
        self.assertEqual(electricity(signal).packet.prompt(), prompt)
        with self.store.connect() as db:
            db.execute("DELETE FROM radar_event")
        self.clock += HOUR
        self.assertEqual(self.tick(), "cached")
        log = self.client().get(BASE).json()["activity"]
        self.assertEqual([item["model"] for item in log["recent"]], ["cached", "ready"])
        self.invoke.assert_called_once()
        with self.store.connect() as db:
            self.assertEqual(count(db, START, "model"), 1)
            self.assertEqual(db.execute("SELECT model_state FROM radar_event WHERE family='grid'").fetchone(), ("cached",))


    def test_inbox_origin_version_and_policy_controls(self):
        self.grid()
        self.tick()
        client = self.client()
        dashboard = client.get(BASE)
        self.assertEqual(dashboard.headers["cache-control"], "no-store")
        data = dashboard.json()
        self.assertEqual(data["unread"], 1)
        self.assertEqual(data["events"][0]["modelState"], "ready")
        self.assertEqual(data["usage"]["estimatedUsd"], .02416)
        self.assertEqual(data["usage"]["reservedUsd"], .1)
        original = data["policy"]
        revision = {**original, "paused": True}
        post = lambda body, headers=HEADERS: client.post(BASE + "/policy", json=body, headers=headers)
        self.assertEqual(post(revision, {}).status_code, 403)
        self.assertEqual(post(revision, {**HEADERS, "Origin": "https://example.com"}).status_code, 403)
        self.assertEqual(post({**revision, "dailyCalls": 1001}).status_code, 422)
        self.assertEqual(post({**revision, "dailyRequests": True}).status_code, 422)
        self.assertEqual(post(revision).status_code, 200)
        self.assertEqual(post(original).json()["detail"], "radar_policy_changed")
        notice = client.get(BASE + "/inbox").json()["latest"][0]
        brief = notice["brief"]
        self.assertEqual(brief["actualModel"], "vendor/actual-model")
        report = data["events"][0]["result"]
        self.assertEqual(brief["review"], {
            "recoveredTopic": None, "opportunity": None, "opportunityGap": None, "verdict": None, "comparison": None, "watchLabel": None,
            "id": report["id"], "createdAt": report["createdAt"],
            "nextCheck": report["reading"]["nextCheck"], "counterpoint": report["reading"]["counterpoint"],
        })
        self.assertEqual(brief["direction"], "risk")
        self.assertIn("MWh", brief["evidence"])
        self.assertFalse({"packet", "reading", "call_id"}.intersection(brief))
        mark = lambda stamp: client.post(BASE + "/seen", headers=HEADERS, json={
            "items": [{"id": notice["id"], "updatedAt": stamp}]}).json()["unread"]
        self.assertEqual(mark((START - HOUR).isoformat()), 1)
        self.assertEqual(mark(notice["updatedAt"]), 0)
        self.invoke.assert_called_once()
        self.assertTrue(client.get(BASE).json()["policy"]["paused"])

    def test_acknowledging_inflight_notice_cannot_hide_later_automatic_reading(self):
        self.grid()
        client = self.client()
        pending = []

        def invoke(config, prompt):
            notice = client.get(BASE + "/inbox").json()["latest"][0]
            self.assertEqual(notice["state"], "running")
            pending.append({"id": notice["id"], "updatedAt": notice["updatedAt"]})
            self.assertEqual(client.post(BASE + "/seen", headers=HEADERS, json={"items": pending}).json()["unread"], 0)
            return answer()

        self.invoke.side_effect = invoke
        self.tick()
        response = client.post(BASE + "/seen", headers=HEADERS, json={"items": pending}).json()
        self.assertEqual(response["unread"], 1)
        self.assertEqual(response["latest"][0]["state"], "ready")
        self.assertNotEqual(response["latest"][0]["updatedAt"], pending[0]["updatedAt"])

    def test_filtering_precedes_page_limit_including_closed_unread_followup(self):
        initial = electricity(self.grid())
        with self.store.connect() as db:
            for i in range(64):
                lead = initial.model_copy(update={"family": f"grid-{i}", "title": f"signal-{i}",
                    "direction": "opportunity" if i == 0 else "risk"})
                _merge(db, [lead], {}, self.clock + timedelta(seconds=i))
                if i == 1:
                    closed = lead.key()
                    stamp = self.clock.isoformat()
                    db.execute("UPDATE radar_event SET closed=?,updated=? WHERE id=?", (stamp, stamp, closed))
                    db.execute("INSERT INTO radar_followup(event,kind,recorded,payload) VALUES(?,?,?,?)",
                               (closed, "grid6", stamp, json.dumps(dict(kind="grid6", through=stamp, recordedAt=stamp,
                                title="后续负荷", text="一项核对", outcome="mixed", source="EIA", sourceUrl=None))))
            db.execute("UPDATE radar_event SET seen=? WHERE closed IS NULL", (self.clock.isoformat(),))
        self.clock += HOUR
        client = self.client()
        first = client.get(BASE, params={"filter": "active"}).json()
        self.assertEqual(len(first["events"]), 50)
        second = client.get(BASE, params={"filter": "active", "before": first["nextBefore"]}).json()
        self.assertIsNone(second["nextBefore"])
        self.assertEqual(len({r["id"] for r in first["events"] + second["events"]}), 63)
        self.assertEqual(client.get(BASE, params={"filter": "opportunity"}).json()["events"][0]["lead"]["title"], "signal-0")
        for category in ("history", "unread", "checked"):
            results = client.get(BASE, params={"filter": category}).json()["events"]
            self.assertEqual([row["id"] for row in results], [closed])
        current = client.get(BASE + "/inbox").json()["latest"][0]
        self.assertEqual((current["priority"], current["state"], current["title"]), (True, "followup", "后续负荷"))
        self.assertEqual(client.get(BASE, params={"filter": "unknown"}).status_code, 422)

    def test_no_manual_or_automatic_overspend(self):
        self.limits(dailyCalls=1)
        self.grid()
        with self.store.connect() as db:
            db.execute("INSERT INTO claude_research_call (id,cache_key,started,reserved_micros,state) "
                       "VALUES('manual','other',?,100000,'expired')", (START.isoformat(),))
        self.assertEqual(self.tick(config=replace(CONFIG, daily=100000)), "budget")
        self.invoke.assert_not_called()
        self.clock += HOUR
        self.tick()
        self.clock += HOUR
        self.grid(delta=12)
        self.tick()
        self.invoke.assert_called_once()
        with self.store.connect() as db:
            self.assertEqual(count(db, self.clock, "model"), 1)
            self.assertEqual(db.execute("SELECT model_state FROM radar_event WHERE closed IS NULL").fetchone(), ("quota",))

    def test_ordinary_source_has_no_reservation_and_persists_changed_cadence(self):
        with self.store.connect() as db:
            self.assertEqual(policy(db).gridHours, 12)
        self.grid()
        client = self.client()
        initial = client.get(BASE).json()["policy"]
        for invalid in [0, 1, "6", True, 25]:
            self.assertEqual(client.post(BASE+"/policy", headers=HEADERS, json={**initial, "gridHours": invalid}).status_code, 422)
        self.assertEqual(client.post(BASE+"/policy", headers=HEADERS, json={**initial, "gridHours": 3}).status_code, 200)
        with self.store.connect() as db:
            self.assertEqual(policy(db).gridHours, 3)
            self.assertEqual(sources(db, self.clock)[0].dueAt, self.clock + 3*HOUR)
            self.assertEqual(count(db, self.clock, "data"), 0)
        self.invoke.assert_not_called()

    def test_expired_lease_cannot_release_its_successor(self):
        old = acquire(self.store, START)
        self.assertIsNone(acquire(self.store, START + timedelta(minutes=4)))
        new = acquire(self.store, START + timedelta(minutes=6))
        self.assertNotEqual(old, new)
        release(self.store, START, old)
        self.assertIsNone(acquire(self.store, START + timedelta(minutes=7)))

    def test_published_prediction_creates_one_unpaid_notice_and_verifies_original_block(self):
        self.only_grid()
        from backend.tests.test_research_grid_outlook import data, END
        client = self.client()
        self.clock = NOW
        self.limits(dailyRequests=2)
        rows = data(n=6)
        def run():
            return self.tick(transport=httpx.MockTransport(lambda req: httpx.Response(
                200, stream=httpx.ByteStream(response_body(readings=rows)))))
        run()
        initial = client.get(BASE).json()
        self.assertEqual(len(initial["outlook"]), 2)
        self.assertEqual(len(initial["events"]), 1)
        original = initial["events"][0]
        self.assertEqual(original["lead"]["topic"], "gridAhead")
        notice = client.get(BASE + "/inbox").json()["latest"][0]
        self.assertEqual((notice["priority"], notice["early"]), (False, "forecast"))
        self.assertIsNone(initial["tracking"])
        before = client.get(BASE + "?review=true").json()["tracking"]["items"]
        self.assertEqual([(e["id"], e["steps"][0]["state"]) for e in before], [(original["id"], "waiting")])
        self.assertTrue(notice["brief"]["evidence"])
        self.assertIsNone(original["lead"]["packet"])
        self.assertEqual(original["lead"]["level"], "watch")
        self.assertEqual(initial["usage"]["requests"], 1)
        self.clock += timedelta(minutes=10)
        self.limits(dailyRequests=0)
        run()
        self.assertEqual(len(client.get(BASE).json()["events"]), 1)
        self.clock = END
        self.limits(dailyRequests=2)
        # New publication has a revised forecast. Actuals exactly match the
        # revised number, yet the archived first forecast remains the benchmark.
        rows = series(0, end=END)
        run()
        final = client.get(BASE).json()
        self.assertEqual(final["outlook"], [])
        self.assertEqual(final["usage"]["requests"], 1)  # New UTC day.
        self.assertEqual(final["events"][0]["id"], original["id"])
        check, = final["events"][0]["checks"]
        self.assertEqual((check["kind"], check["outcome"]), ("gridAhead", "challenge"))
        self.assertIn("+16.28%", check["text"])
        notice = client.get(BASE + "/inbox").json()["latest"][0]
        self.assertEqual((notice["early"], notice["brief"]["evidence"]), ("missed", check["text"]))
        after, = client.get(BASE + "?review=true&filter=active").json()["tracking"]["items"]
        self.assertTrue(after["closed"])
        self.assertEqual(after["steps"][0]["state"], "challenge")
        self.assertEqual(after["steps"][0]["check"], check)
        self.invoke.assert_not_called()

    def test_revised_forecast_withdraws_without_refiring_on_the_same_day(self):
        from backend.tests.test_research_grid_outlook import data
        from backend.research_grid_outlook import outlooks
        self.clock = NOW
        client = self.client()
        for amount in (86000, 99000, 125000):
            rows = data(amount)
            with self.store.connect() as db:
                _store(db, "grid", self.clock, "ok", 4 * HOUR, Digest(
                    grid=load_signal(rows, self.clock), outlook=outlooks(rows, self.clock)))
            self.tick()
            self.clock += timedelta(minutes=10)
        item, = client.get(BASE).json()["events"]
        self.assertEqual(item["reason"], "revised")
        notice = client.get(BASE + "/inbox").json()["latest"][0]
        self.assertEqual(notice["early"], "withdrawn")
        self.assertEqual(client.get(BASE + "?review=true").json()["tracking"]["items"], [])
        self.assertIn("撤回", notice["title"])
        self.assertEqual(item["lead"]["outlook"]["changePct"], -14)
        self.assertEqual(item["checks"], [])
        self.invoke.assert_not_called()

    def test_http_request_debits_shared_and_automatic_budgets_once(self):
        self.only_grid()
        seen = []
        def endpoint(req):
            seen.append(req.url.host)
            return httpx.Response(200, stream=httpx.ByteStream(response_body()))
        self.limits(dailyRequests=1)
        transport = httpx.MockTransport(endpoint)
        self.tick(transport=transport)
        self.clock += 6 * HOUR
        self.tick(transport=transport)
        self.assertEqual(seen, ["api.eia.gov"])
        usage = public_usage(self.store, "grid", self.clock)
        self.assertEqual((usage.requestsToday, usage.bodyBytesToday), (1, len(response_body())))
        self.assertEqual(self.invoke.call_count, 1)
        with self.store.connect() as db:
            self.assertEqual(count(db, self.clock, "data"), 1)
            self.assertEqual(read_document(db, "grid", self.clock).grid.state, "stale")
            self.assertEqual(db.execute("SELECT reason FROM radar_event").fetchone(), ("expired",))

    def test_http_304_validation_does_not_renew_the_observation(self):
        self.only_grid()
        self.limits(dailyRequests=5)
        requests = []
        def endpoint(req):
            requests.append(req.headers.get("if-none-match"))
            if len(requests) == 1:
                return httpx.Response(200, stream=httpx.ByteStream(response_body()), headers={"etag": '"grid"'})
            return httpx.Response(304, headers={"etag": '"grid"'})
        self.tick(transport=httpx.MockTransport(endpoint))
        self.clock += 6 * HOUR
        self.tick(transport=httpx.MockTransport(endpoint))
        self.assertEqual(requests, [None, '"grid"'])
        with self.store.connect() as db:
            self.assertEqual(sources(db, self.clock)[0].state, "stale")
            self.assertEqual(count(db, self.clock, "data"), 2)

    def test_missing_evidence_does_not_infer_recovery_or_invoke(self):
        self.grid(hours=3)
        self.tick()
        self.clock += HOUR
        with self.store.connect() as db:
            db.execute("UPDATE radar_source SET document=NULL")
        self.tick()
        self.invoke.assert_not_called()
        with self.store.connect() as db:
            self.assertIsNone(db.execute("SELECT closed FROM radar_event").fetchone()[0])

    def test_interval_observation_is_history_only_idempotent_and_free(self):
        self.only_grid()
        self.grid(hours=0)
        self.limits(dailyRequests=8)
        self.clock += HOUR * 4
        readings = series(0, end=self.clock)
        for i in range(1, 4):
            readings[self.clock - HOUR * i]["D"] = 90000
        transport = httpx.MockTransport(lambda r: httpx.Response(200, stream=httpx.ByteStream(response_body(readings=readings))))
        self.tick(transport=transport)
        self.limits(dailyRequests=0)
        self.clock += HOUR
        self.tick()
        client = self.client()
        self.assertEqual(client.get(BASE, params={"filter": "active"}).json()["events"], [])
        history = client.get(BASE, params={"filter": "history"}).json()["events"]
        self.assertEqual([(r["reason"],r["modelState"]) for r in history], [("interval","local")])
        self.assertEqual(client.get(BASE+"/inbox").json()["latest"][0]["priority"], False)
        self.assertEqual(public_usage(self.store, "grid", self.clock).requestsToday, 1)
        self.invoke.assert_not_called()

    def test_throttle_records_pause(self):
        self.only_grid()
        self.limits(dailyRequests=5)
        transport = httpx.MockTransport(lambda req: httpx.Response(429, headers={"retry-after": "3600"}))
        self.tick(transport=transport)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT provider FROM public_source_pause").fetchone(), ("grid",))
            self.assertEqual(count(db, self.clock, "data"), 1)
            self.assertIsNone(read_document(db, "grid", self.clock))
        self.invoke.assert_not_called()



class HeadlineTest(TestCase):
    def test_origin_filter_and_dedup(self):
        for url in ("http://www.eia.gov/x", "https://www.eia.gov@untrusted.test/x",
                    "https://www.eia.gov.attacker.test/x", "https://www.eia.gov/\\x",
                    "https://www.eia.gov:444/x", "https://127.0.0.1", "javascript:alert(1)"):
            self.assertIsNone(clean_url("eia", url))
        self.assertEqual(clean_url("eia", "https://www.eia.gov/detail.php?id=4&utm_source=x#y"),
                         "https://www.eia.gov/detail.php?id=4")

    def test_expiry_and_restoration_messages_do_not_become_new_alerts(self):
        data = Headline(title="Service disruption in cloud", url="https://status.cloud.google.com/incidents/xyz",
                        at=START, updatedOnly=True)
        self.assertIsNone(news("cloud", data, START - HOUR))
        self.assertIsNone(news("cloud", data, START + 12 * HOUR))
        self.assertEqual(news("cloud", data, START).level, "watch")
        self.assertIsNone(news("cloud", data, START).packet)
        data.title = "RESOLVED: Service disruption in cloud"
        self.assertIsNone(news("cloud", data, START))

    def test_rejects_declared_entities_before_parser(self):
        with patch("subprocess.run") as invoke:
            with self.assertRaises(ValueError):
                parse_titles("fed", b'<!DOCTYPE foo [<!ENTITY x "data">]><rss>&x;</rss>', START)
            invoke.assert_not_called()


    @skipUnless(os.getenv("RICHMAN_TEST_AIHOT_RSS"), "optional official feed samples")
    def test_official_feed_titles(self):
        folder = Path(os.environ["RICHMAN_TEST_AIHOT_RSS"])
        for key in FEEDS:
            with self.subTest(key=key):
                rows = parse_titles(key, (folder / (key + ".xml")).read_bytes(), NOW)
                self.assertTrue(rows or key == "azure")
                self.assertTrue(all(r.url == clean_url(key, r.url) and r.at <= NOW for r in rows))
                self.assertEqual(len(rows), len({r.url for r in rows}))
                self.assertTrue(all(set(r.model_dump()) == {"url", "title", "at", "updatedOnly"} for r in rows))
