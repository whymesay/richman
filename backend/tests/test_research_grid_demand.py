from datetime import timedelta
from dataclasses import replace
import os
from unittest.mock import patch
from unittest import TestCase

from backend.research_grid import HOUR, load_signal
from backend.research_grid_demand import actual_only, check, daily_rows, watch
from backend.research_grid_replay import retain_hours
from backend.research_radar import _merge
from backend.research_radar_followup import tracked_rows
from backend.research_radar_feeds import Digest, _store
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import series
from backend.tests.test_research_radar_weather import END, reports, readings


class ActualDemandTest(TestCase):
    def setUp(self):
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.rows = series(24, -12, END)
        del self.rows[END]["DF"]

    def _start_study(self, request_cash=False, check_bounds=False):
        from backend.research_agent_queue import missions
        from backend.research_radar import tick
        from backend.research_radar_store import policy, update_policy
        from backend.tests.test_research_claude import CONFIG, result

        self.enterContext(patch.dict(os.environ, {}, clear=True))
        with self.store.connect() as db:
            settings = policy(db)
            retain_hours(db, END, grid=self.rows)
            _store(db, "grid", END, "ok", 4 * HOUR, Digest(grid=load_signal(self.rows, END)))
            _store(db, "weather", END, "ok", 12 * HOUR, Digest(temperatures=readings(reports())))
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 0}))

        def respond(config, prompt, instructions, schema, exchange, *, native):
            reopened = '"recovered":"pjmForecast"' in prompt
            regional = '"recovered":"pjmRegion"' in prompt
            together = '"recovered":"pjmWindow"' in prompt
            early = '"recovered":"pjmEarly"' in prompt
            later = next((t for t in ("pjmAfter6", "pjmAfter24") if f'"recovered":"{t}"' in prompt), None)
            cash = '"recovered":"MU.cash"' in prompt
            data = exchange("previous" if reopened or regional or together or cash or early or later else "evidence", "pjm.17")
            self.assertIn("X1", data["watchable"])
            refs = ["E7", "X1"]
            if cash:
                rows = exchange("evidence", "MU.cash")
                self.assertTrue(rows["watchable"])
                refs.append(rows["watchable"][0])
            if early:
                sample = exchange("evidence", "pjmEarly")
                self.assertEqual(sample["watchable"], [])
                self.assertEqual([f["value"] for f in sample["facts"]], [-12, 10, 264000, 300000, 1])
                refs.extend(["X2", "X3", "X6"])
            if later:
                self.assertIn("changedWindowRule", prompt)
                audit = exchange("evidence", later)
                self.assertEqual(audit["watchable"], [])
                self.assertEqual(len(audit["facts"]), 4)
                refs.extend(f["ref"] for f in audit["facts"])
            if not reopened and not regional and not together and not cash and not early and not later:
                if request_cash:
                    self.assertIn("MU.cash", prompt)
                    self.assertEqual(exchange("web_fetch", "MU.cash")["status"], "queued")
                self.assertEqual(exchange("sensitivity", "private"), {"status": "not_available"})
                self.assertEqual(exchange("evidence", "pjmPeers"), {"status": "not_available"})
                if check_bounds:
                    self.assertIn("boundsRule", prompt)
                    self.assertEqual(exchange("evidence", "pjmBounds"), {"status": "not_available"})
                    test = exchange("sensitivity", "pjmBounds")
                    self.assertEqual([row["value"] for row in test["facts"]], [1, 1, 6, 5])
                    refs.extend(f["ref"] for f in test["facts"])
                else:
                    test = exchange("sensitivity", "pjmPeers")
                    self.assertEqual([row["value"] for row in test["facts"]], [4, 4, 4, 4])
                    refs.append(test["facts"][0]["ref"])
                self.assertEqual(test["watchable"], [])
            if together:
                self.assertIn("windowRule", prompt)
                merged = exchange("evidence", "pjmWindow")
            if reopened or together:
                audit = merged if together else exchange("evidence", "pjmForecast")
                self.assertEqual(audit["watchable"], [])
                values = {f["label"]: f for f in audit["facts"] if " 6 小时" in f["basis"]}
                self.assertEqual(values["实际电量"]["value"], 528000)
                self.assertEqual(values["日前预测电量"]["value"], 528000)
                self.assertEqual(values["相对预测偏差"]["value"], 0)
                refs.extend(values[key]["ref"] for key in ("日前预测电量", "相对预测偏差"))
            if regional or together:
                audit = merged if together else exchange("evidence", "pjmRegion")
                self.assertEqual(audit["watchable"], [])
                values = {f["label"]: f for f in audit["facts"]}
                self.assertEqual(values["实际电量" if together else "PJM 实测总电量"]["value"], 528000)
                self.assertEqual(values["Dominion 分区变化"]["value"], -25)
                self.assertEqual(values["其余 PJM 变化"]["value"], -8.75)
                self.assertEqual(values["Dominion 电量差"]["value"], -30000)
                self.assertEqual(values["其余 PJM 电量差"]["value"], -42000)
                self.assertEqual(values["PJM 总电量差"]["value"], -72000)
                refs.extend(values[key]["ref"] for key in ("Dominion 分区变化", "其余 PJM 变化"))
            answer = result(num_turns=3)
            answer["structured_output"].update(
                observation={"text": "同期用电偏低。", "refs": ["E6", "E7", "E8", "E14"]},
                comparison={"text": "同期与预测分开核对。", "refs": refs},
                verdict="challenges" if reopened else "unresolved", watchRef="X1", trigger="decrease")
            return answer

        invoke = self.enterContext(patch("backend.research_agent.run_session", side_effect=respond))
        config = replace(CONFIG, agent_enabled=True)
        self.assertEqual(tick(self.store, lambda: END, config=config), "ready")
        with self.store.connect() as db:
            task, = missions(db, END)
            self.assertIn("sensitivity", task.tools)
            self.assertEqual(task.sourceRequest.topic, "pjmWindow")
            self.assertEqual(len(task.gridSlots), 6)
            self.assertEqual(task.gridSlots[-1].hour, END)
            self.assertIsNone(task.gridSlots[-1].forecast)
            self.assertEqual(sum(slot.demand is not None for slot in task.gridSlots), 6)
            self.assertTrue(all(slot.dominion is None for slot in task.gridSlots))
            self.assertIsNone(task.sourceRequest.receivedAt)
        return invoke, config, tick, missions

    def test_eia_announcement_only_uses_one_flexible_slot_for_a_published_study(self):
        import httpx
        from backend.research_radar_feeds import Headline, RequestPlan
        from backend.research_radar_store import acquire, count, policy, update_policy
        from backend.research_uprates import request, verify
        from pathlib import Path
        sample = os.getenv("RICHMAN_TEST_UPRATES")
        item = Headline(title="Operators plan to increase nuclear capacity by 1 gigawatt by 2034 from planned uprates",
                        url="https://www.eia.gov/todayinenergy/detail.php?id=68644",
                        at=END - HOUR * 8, updatedOnly=False)
        now = END + HOUR
        plan = RequestPlan(flexibleLeft=2, released=0, nextRelease=None)
        with self.store.connect() as db:
            _store(db, "eia", END, "ok", HOUR * 24, Digest(headlines=[item]))
            self.assertIsNone(request(db, now, plan))
        self._start_study()
        with self.store.connect() as db:
            settings = policy(db)
            self.assertEqual(request(db, now, plan)[0], item)
            plan.flexibleLeft = 1
            self.assertIsNone(request(db, now, plan))
            plan.released = 1
            plan.weeklyFor = "cftc"
            self.assertIsNone(request(db, now, plan))
            plan.weeklyFor = None
            for bad in [item.model_copy(update={"url": item.url + "&extra=1"}),
                        item.model_copy(update={"updatedOnly": True}), item.model_copy(update={"at": now + HOUR})]:
                _store(db, "eia", END, "ok", HOUR * 24, Digest(headlines=[bad]))
                self.assertIsNone(request(db, now, plan))
            _store(db, "eia", END, "ok", HOUR * 24, Digest(headlines=[item]))
        update_policy(self.store, settings.model_copy(update={"dailyRequests": 10}))
        token = acquire(self.store, now)
        body = Path(sample).read_bytes() if sample else b"<html>No matching article</html>"
        seen = []

        def handle(req):
            seen.append(str(req.url))
            return httpx.Response(200, content=body)
        for _ in range(2):
            verify(self.store, now, token, lambda: now, httpx.MockTransport(handle))
        self.assertEqual(seen, [item.url])
        with self.store.connect() as db:
            self.assertEqual(count(db, now, "data"), 1)
            raw, = db.execute("SELECT payload FROM radar_uprates").fetchone()
        if not sample:
            self.assertIsNone(raw)
            return
        from backend.research_uprates import parse, Uprates, valid
        data = Uprates.model_validate_json(raw)
        self.assertEqual((data.megawatts, data.pjmShare, data.perry, data.salem), (1049, 60, 213, 110))
        self.assertTrue(valid(data.facts()))
        for changed in [body.replace(b"1,049", b"5,049"), body.replace(b"68644", b"68645"),
                        body.replace(b"213 megawatts", b"912 megawatts"), body.replace(b"December 18", b"December 19")]:
            with self.assertRaises(ValueError):
                parse(changed, item)

    def _add_dom(self, at):
        dom = {t: 20000 for t in self.rows}
        for i in range(6):
            dom[END - i * HOUR] = 15000
        with self.store.connect() as db:
            retain_hours(db, at, dom=dom)
            _store(db, "dom", at, "ok", 24 * HOUR, Digest(regionalThrough=max(dom)))

    def _add_forecast(self, at):
        with self.store.connect() as db:
            for i in range(24):
                self.rows[END - i * HOUR]["DF"] = 88000
            self.rows[END + HOUR] = {"D": 110000, "DF": 110000}
            retain_hours(db, at, grid=self.rows)
            _store(db, "grid", at, "ok", 4 * HOUR, Digest(grid=load_signal(self.rows, END + HOUR)))

    def test_pending_issuer_survives_window_review_and_same_scan_arrival(self):
        from backend.research_agent_queue import watched_sources
        from backend.research_public import micron_report
        from backend.tests.test_research_micron import fixture, URL

        invoke, config, tick, missions = self._start_study(request_cash=True)
        with self.store.connect() as db:
            self.assertTrue({"micron_ir", "grid", "dom"} <= watched_sources(db, END, config))
            first, = missions(db, END)
            self.assertEqual([r.topic for r in first.alsoWaiting], ["MU.cash"])
            self.assertEqual(db.execute("SELECT count(*) FROM radar_debit WHERE kind='data'").fetchone()[0], 0)
        at = END + HOUR
        self._add_forecast(at)
        self._add_dom(at)
        doc = micron_report(fixture().replace(b">100<", b">80<").replace(b">40<", b">20<", 1), URL, at.date())
        stamp = at.isoformat()
        with self.store.connect() as db:
            db.execute("INSERT INTO public_research_feed VALUES ('micron_ir',?,?,'ok',?,?)",
                       (stamp, stamp, stamp, doc.model_dump_json()))
        self.assertEqual(tick(self.store, lambda: at, config=config), "ready")
        with self.store.connect() as db:
            current, first = missions(db, at)
            self.assertEqual(first.sourceRequest.topic, "pjmWindow")
            self.assertEqual(current.sourceRequest.topic, "MU.cash")
            self.assertEqual(current.alsoWaiting, [])
            self.assertIn("micron_ir", watched_sources(db, at, config))
        self.assertEqual(tick(self.store, lambda: at + HOUR, config=config), "ready")
        self.assertIsNone(tick(self.store, lambda: at + 2 * HOUR, config=config))
        with self.store.connect() as db:
            last, prior, original = missions(db, at + 2 * HOUR)
            self.assertEqual(last.previousId, prior.reportId)
            self.assertEqual(prior.previousId, original.reportId)
            self.assertEqual(last.tools, ["previous", "evidence"])
            self.assertIsNone(last.sourceRequest)
            self.assertNotIn("micron_ir", watched_sources(db, at + 2 * HOUR, config))
        self.assertEqual(invoke.call_count, 3)

    def test_failed_region_waits_for_independent_evidence_at_same_observation(self):
        from backend.tests.test_research_claude import result
        invoke, config, tick, missions = self._start_study()
        self._add_dom(END + HOUR)
        respond = invoke.side_effect
        invoke.side_effect = lambda *args, **kwargs: result(num_turns=2, structured_output={})
        self.assertEqual(tick(self.store, lambda: END + HOUR, config=config), "failed")
        self.assertIsNone(tick(self.store, lambda: END + 2 * HOUR, config=config))
        with self.store.connect() as db:
            failed, first = missions(db, END + 2 * HOUR)
            self.assertEqual((failed.state, first.state), ("failed", "waiting"))
            self.assertEqual(first.sourceRequest.topic, "pjmRegion")
            self.assertEqual([q.topic for q in first.alsoWaiting], ["pjmForecast"])
            self.assertEqual(failed.previousId, first.reportId)
        self.assertEqual(invoke.call_count, 2)
        invoke.side_effect = respond
        self._add_forecast(END + 3 * HOUR)
        self.assertEqual(tick(self.store, lambda: END + 3 * HOUR, config=config), "ready")
        self.assertIsNone(tick(self.store, lambda: END + 4 * HOUR, config=config))
        with self.store.connect() as db:
            current, failed, first = missions(db, END + 4 * HOUR)
            self.assertEqual(current.previousId, first.reportId)
            self.assertEqual(first.state, "resumed")
            self.assertIsNone(current.sourceRequest)
            self.assertEqual(current.studyCost.calls, 3)
            issued = db.execute("SELECT as_of,topic FROM radar_agent_delivery ORDER BY rowid").fetchall()
            self.assertEqual(issued[0][0], issued[1][0])
            self.assertEqual([row[1] for row in issued], ["pjmRegion", "pjmWindow"])
        self.assertEqual(invoke.call_count, 3)

    def test_first_disjoint_three_hours_continue_without_consuming_the_forecast_request(self):
        invoke, config, tick, missions = self._start_study()
        for index, demand in enumerate((89000, 87000, 88000, 88000), 1):
            self.rows[END + index * HOUR] = {"D": demand}
        at = END + 4 * HOUR
        with self.store.connect() as db:
            retain_hours(db, at, grid=self.rows)
            _store(db, "grid", at, "ok", 4 * HOUR, Digest(grid=load_signal(self.rows, at)))
        self.assertEqual(tick(self.store, lambda: at, config=config), "ready")
        self.assertIsNone(tick(self.store, lambda: at + timedelta(minutes=2), config=config))
        with self.store.connect() as db:
            current, first = missions(db, at + timedelta(minutes=2))
            self.assertEqual(current.previousId, first.reportId)
            self.assertEqual(first.sourceRequest.topic, "pjmEarly")
            self.assertEqual(current.sourceRequest.topic, "pjmWindow")
            self.assertIsNone(current.sourceRequest.receivedAt)
        self.assertEqual(invoke.call_count, 2)

    def test_early_sample_retains_first_observations_after_hour_and_peer_revision(self):
        from backend.research_grid_early import capture, read
        from backend.research_radar_signals import Lead
        self._start_study()
        at = END + 4 * HOUR
        with self.store.connect() as db:
            lead = Lead.model_validate_json(db.execute("SELECT payload FROM radar_event WHERE closed IS NULL").fetchone()[0])
            for i, demand in enumerate((89000, 87000, 88000, 88000), 1):
                self.rows[END + i * HOUR] = {"D": demand}
            retain_hours(db, at, grid=self.rows)
            _store(db, "grid", at, "ok", 4 * HOUR, Digest(grid=load_signal(self.rows, at)))
            capture(db, lead, END, at, self.rows)
            self.assertIsNone(read(db, lead, END, at - HOUR))
            early = read(db, lead, END, at)
            self.assertEqual(early.first, early.latest)
            self.assertEqual(early.first.actualMWh, 264000)
            self.assertFalse(early.referenceChanged)
            self.assertEqual([h.repeated for h in early.rows], [False, False, False, True])
            self.rows[END + HOUR]["D"] = 100000
            self.rows[END + HOUR - timedelta(weeks=1)]["D"] = 95000
            retain_hours(db, at + HOUR, grid=self.rows)
            capture(db, lead, END, at + HOUR, self.rows)
            revised = read(db, lead, END, at + HOUR)
            self.assertTrue(revised.referenceChanged)
            self.assertEqual(revised.first, early.first)
            self.assertEqual(revised.latest.actualMWh, 275000)
            db.execute("UPDATE radar_grid_early SET payload=json_set(payload,'$.actual[1]',99000)")
            self.assertIsNone(read(db, lead, END, at + HOUR))

    def _append_observations(self, ending_hour, values):
        at = END + ending_hour * HOUR
        for i, value in enumerate(values, 1):
            self.rows[at + (i - len(values)) * HOUR] = {"D": value}
        with self.store.connect() as db:
            retain_hours(db, at, grid=self.rows)
            _store(db, "grid", at, "ok", 4 * HOUR, Digest(grid=load_signal(self.rows, at)))
        return at

    def test_complete_windows_reopen_on_reversion_then_reversal(self):
        invoke, config, tick, missions = self._start_study()
        at = self._append_observations(6, [99000, 101000, 99000, 101000, 99000, 101000])
        self.assertEqual(tick(self.store, lambda: at, config=config), "ready")
        self.assertIsNone(tick(self.store, lambda: at + timedelta(minutes=2), config=config))
        with self.store.connect() as db:
            current, first = missions(db, at + timedelta(minutes=2))
            self.assertEqual(first.sourceRequest.topic, "pjmAfter6")
            self.assertEqual(current.sourceRequest.topic, "pjmWindow")
        later = self._append_observations(24, [112000, 114000, 115000, 114000, 113000, 112000])
        self.assertEqual(tick(self.store, lambda: later, config=config), "ready")
        with self.store.connect() as db:
            last, previous, first = missions(db, later + timedelta(minutes=1))
            self.assertEqual(previous.sourceRequest.topic, "pjmAfter24")
            self.assertEqual(last.previousId, previous.reportId)
            self.assertEqual(last.sourceRequest.topic, "pjmWindow")
        self.assertEqual(invoke.call_count, 3)

    def test_unchanged_then_repeated_challenge_do_not_request_inference(self):
        invoke, config, tick, missions = self._start_study()
        at = self._append_observations(6, [88000, 87000, 86000, 87000, 88000, 86000])
        self.assertIsNone(tick(self.store, lambda: at, config=config))
        self.assertEqual(invoke.call_count, 1)
        # The independent day-over-day watch can still fire at hour 24.
        later = self._append_observations(24, [99000, 99000, 100000, 101000, 99000, 101000])
        from backend.research_public import FeedBatch
        from backend.research_radar_followup import record_followups
        from backend.research_agent_queue import _grid_review
        from backend.research_radar_signals import Lead
        with self.store.connect() as db:
            db.execute("BEGIN")
            record_followups(db, FeedBatch(self.store, db, later), later)
            lead = Lead.model_validate_json(db.execute("SELECT payload FROM radar_event WHERE observed=?",
                                                       (END.isoformat(),)).fetchone()[0])
            self.assertIsNone(_grid_review(db, lead, END, later))

    def test_repeated_hours_do_not_confirm_or_block_a_later_verified_reading(self):
        from backend.research_radar_followup import followups
        from backend.research_radar_assessment import assess
        from types import SimpleNamespace

        invoke, config, tick, missions = self._start_study()
        at = self._append_observations(6, [99000, 101000, 99000, 99000, 99001, 101000])
        self.assertIsNone(tick(self.store, lambda: at, config=config))
        self.assertIsNone(tick(self.store, lambda: at + timedelta(minutes=2), config=config))
        with self.store.connect() as db:
            first, = missions(db, at)
            notices = [c for c in followups(db, first.eventId) if c.kind == "repeatDemand6"]
            self.assertEqual(len(notices), 1)
            self.assertIn("99,000 MWh", notices[0].text)
            self.assertIsNone(assess(SimpleNamespace(checks=notices, result=None), at))
            self.assertFalse(any(c.kind == "demand6" for c in followups(db, first.eventId)))
        next_scan = self._append_observations(7, [99000, 101000, 99000, 101000, 99001, 101000, 100000])
        self.assertEqual(tick(self.store, lambda: next_scan, config=config), "ready")
        with self.store.connect() as db:
            saved = {c.kind: c for c in followups(db, first.eventId)}
            self.assertEqual(saved["repeatDemand6"], notices[0])
            self.assertEqual(saved["demand6"].outcome, "challenge")
        self.assertEqual(invoke.call_count, 2)

    def test_identical_readings_in_initial_three_do_not_trigger(self):
        invoke, config, tick, _ = self._start_study()
        for i in range(1, 4):
            self.rows[END + i * HOUR] = {"D": 84000}
        at = END + 3 * HOUR
        with self.store.connect() as db:
            retain_hours(db, at, grid=self.rows)
            _store(db, "grid", at, "ok", 4 * HOUR, Digest(grid=load_signal(self.rows, at)))
        self.assertIsNone(tick(self.store, lambda: at, config=config))
        self.assertEqual(invoke.call_count, 1)

    def test_region_first_does_not_wait_for_forecast_or_request_region_twice(self):
        invoke, config, tick, missions = self._start_study()
        self._add_dom(END + HOUR)
        self.assertEqual(tick(self.store, lambda: END + HOUR, config=config), "ready")
        with self.store.connect() as db:
            regional, first = missions(db, END + HOUR)
            self.assertEqual(first.sourceRequest.topic, "pjmRegion")
            self.assertEqual(regional.sourceRequest.topic, "pjmForecast")
        self._add_forecast(END + 2 * HOUR)
        self.assertEqual(tick(self.store, lambda: END + 2 * HOUR, config=config), "ready")
        with self.store.connect() as db:
            final = missions(db, END + 2 * HOUR)[0]
            self.assertIsNone(final.sourceRequest)
        self.assertIsNone(tick(self.store, lambda: END + 3 * HOUR, config=config))
        self.assertEqual(invoke.call_count, 3)

    def test_same_cutoff_live_grid_alert_uses_existing_investigation(self):
        from backend.research_agent_queue import forecast_study
        from backend.research_radar_signals import Lead

        invoke, config, tick, missions = self._start_study()
        self._add_dom(END + HOUR)
        with self.store.connect() as db:
            self.rows[END]["DF"] = 100000
            retain_hours(db, END + HOUR, grid=self.rows)
            _store(db, "grid", END + HOUR, "ok", 4 * HOUR, Digest(grid=load_signal(self.rows, END)))
            first, = missions(db, END + HOUR)

        def confirmed(*args, **kwargs):
            from backend.tests.test_research_claude import result as response
            result = response(num_turns=3)
            exchange = args[4]
            exchange("previous", "pjm.17")
            merged = exchange("evidence", "pjmWindow")
            facts = {r["label"]: r for r in merged["facts"]}
            self.assertEqual(facts["日前预测电量"]["value"], 600000)
            result["structured_output"].update(
                observation={"text": "同期用电下降。", "refs": ["E6", "E7", "E8", "E14"]},
                comparison={"text": "实测低于预测。", "refs": ["X1", "E7", "X3", "X4", "X5", "X6"]},
                verdict="supports", watchRef="X1", trigger="decrease")
            return result

        invoke.side_effect = confirmed
        self.assertEqual(tick(self.store, lambda: END + HOUR, config=config), "ready")
        self.assertIsNone(tick(self.store, lambda: END + 2*HOUR, config=config))
        self.assertEqual(invoke.call_count, 2)
        with self.store.connect() as db:
            state, call, raw = db.execute("SELECT model_state,call_id,payload FROM radar_event WHERE family='grid'").fetchone()
            self.assertEqual((state, call), ("linked", None))
            lead = Lead.model_validate_json(raw)
            self.assertEqual(forecast_study(db, lead, END + HOUR), first.eventId)
            self.assertIsNone(forecast_study(db, lead.model_copy(update={"observedAt": END+HOUR}), END+HOUR))

    def test_both_sources_share_one_review(self):
        invoke, config, tick, missions = self._start_study()
        self._add_dom(END + HOUR)
        self._add_forecast(END + HOUR)
        self.assertEqual(tick(self.store, lambda: END + HOUR, config=config), "ready")
        self.assertIsNone(tick(self.store, lambda: END + 2 * HOUR, config=config))
        with self.store.connect() as db:
            current, first = missions(db, END + 2 * HOUR)
            self.assertIsNone(current.sourceRequest)
            self.assertEqual(first.sourceRequest.topic, "pjmWindow")
            self.assertEqual(first.sourceRequest.receivedAt, END + HOUR)
            self.assertEqual(current.tools, ["previous", "evidence"])
        self.assertEqual(invoke.call_count, 2)

    def test_delayed_forecast_reopens_the_same_study_without_clicking(self):
        invoke, CONFIG, tick, missions = self._start_study()
        self._add_forecast(END + HOUR)
        self.assertEqual(tick(self.store, lambda: END + HOUR, config=CONFIG), "ready")
        self.assertIsNone(tick(self.store, lambda: END + 2 * HOUR, config=CONFIG))
        with self.store.connect() as db:
            next_task, old = missions(db, END + 2 * HOUR)
            self.assertEqual(next_task.previousId, old.reportId)
            self.assertEqual(next_task.verdict, "challenges")
            self.assertEqual(old.sourceRequest.receivedAt, END + HOUR)
            self.assertEqual(next_task.tools, ["previous", "evidence"])
            self.assertEqual(next_task.sourceRequest.topic, "pjmRegion")
            dom = {t: 20000 for t in self.rows}
            for i in range(6):
                dom[END - i * HOUR] = 15000
            del dom[END]
            retain_hours(db, END + 3 * HOUR, dom=dom)
            _store(db, "dom", END + 3 * HOUR, "ok", 24 * HOUR, Digest(regionalThrough=max(dom)))
        self.assertIsNone(tick(self.store, lambda: END + 3 * HOUR, config=CONFIG))
        self.assertEqual(invoke.call_count, 2)
        with self.store.connect() as db:
            dom[END] = 15000
            retain_hours(db, END + 4 * HOUR, dom=dom)
            _store(db, "dom", END + 4 * HOUR, "ok", 24 * HOUR, Digest(regionalThrough=max(dom)))
        self.assertEqual(tick(self.store, lambda: END + 4 * HOUR, config=CONFIG), "ready")
        self.assertIsNone(tick(self.store, lambda: END + 5 * HOUR, config=CONFIG))
        with self.store.connect() as db:
            from backend.research_radar_followup import followups
            area, earlier, first = missions(db, END + 5 * HOUR)
            self.assertEqual(area.previousId, earlier.reportId)
            self.assertEqual(area.tools, ["previous", "evidence"])
            self.assertIsNone(area.sourceRequest)
            check, = (c for c in followups(db, first.eventId) if c.kind == "region")
            self.assertEqual((check.through, check.outcome), (END, "support"))
        self.assertEqual(invoke.call_count, 3)

    def test_missing_forecasts_only_bound_the_direction(self):
        from backend.research_grid_partial import bounds

        self._start_study(check_bounds=True)
        # Exact two percent qualifies, a single MWh inside the threshold does not.
        data = bounds([102000, 98000, 101999, 98001, 100000, 100000], [100000]*4 + [None, None])
        self.assertEqual((data.highMax, data.lowMax, data.required, data.neutralMWh), (3, 3, 5, 200000))
        one = bounds([100000] * 6, [100000]*5 + [None])
        self.assertEqual((one.highMax, one.lowMax, one.required), (1, 1, 5))

    def test_partial_hour_coverage_stays_frozen_after_late_forecast(self):
        from backend.research_grid_partial import read, packet_for
        from backend.research_radar_signals import Lead
        from backend.research_agent_web import document

        self._start_study()
        with self.store.connect() as db:
            lead = Lead.model_validate_json(db.execute("SELECT payload FROM radar_event WHERE closed IS NULL").fetchone()[0])
            snapshot = read(db, lead, END, END)
            self.assertEqual(snapshot.missing, [END])
            self.assertEqual((snapshot.bounds.lowMax, snapshot.bounds.highMax, snapshot.bounds.neutralMWh),
                             (6, 1, 28000))
            self.assertEqual((snapshot.matched, snapshot.demandMWh, snapshot.forecastMWh, snapshot.deviationPct),
                             (5, 440000, 500000, -12))
            self.assertEqual(document(lead.packet).topic, "pjmOfficial")
        self._add_forecast(END + HOUR)
        with self.store.connect() as db:
            self.assertEqual(read(db, lead, END, END + HOUR), snapshot)
            self.assertEqual([f.value for f in packet_for(db, lead, END + HOUR).facts], [5, 440000, 500000, -12])
            db.execute("UPDATE radar_grid_pairs SET payload=json_set(payload,'$.actual[0]',100000)")
            self.assertIsNone(read(db, lead, END, END + HOUR))

    def test_followup_on_independent_actual_windows_without_forecast(self):
        from backend.research_grid_demand import persistence, persistence_packet
        from backend.research_radar_followup import record_followups, followups
        from backend.research_radar_tracking import questions
        from backend.research_public import FeedBatch

        with self.store.connect() as db:
            retain_hours(db, END, grid=self.rows)
            lead = watch(db, load_signal(self.rows, END), END)
            _merge(db, [lead], {}, END)
            targets = {k: t for k, _, _, t in questions(lead)}
            self.assertEqual((targets["demand6"], targets["demand24"]), (END + 6*HOUR, END + 24*HOUR))
            for i in range(1, 25):
                self.rows[END + i * HOUR] = {"D": (87000 if i <= 6 else 100000) + (-1)**i}
            self.assertFalse(list(persistence(lead, self.rows, END + 5 * HOUR)))
            del self.rows[END + HOUR]
            self.assertFalse(list(persistence(lead, self.rows, END + 6 * HOUR)))
            self.rows[END + HOUR] = {"D": 86999}
            later = END + 26 * HOUR
            retain_hours(db, later, grid=self.rows)
            batch = FeedBatch(self.store, db, later)
            self.assertIsNone(persistence_packet(db, lead, later))
            record_followups(db, batch, later)
            results = {c.kind: c for c in followups(db, lead.key())}
            self.assertEqual(results["demand6"].outcome, "support")
            self.assertEqual(results["demand6"].through, END + 6 * HOUR)
            self.assertEqual(results["demand24"].outcome, "challenge")
            self.assertNotIn("gridDemand", results)
            audit = persistence_packet(db, lead, later)
            self.assertEqual(len(audit.facts), 8)
            self.assertEqual(audit.facts[0].value, -13)
            self.rows[END + HOUR] = {"D": 120000}
            first, *_ = persistence(lead, self.rows, later)
            self.assertEqual(first[0].outcome, "mixed")
            retain_hours(db, later, grid=self.rows)
            record_followups(db, batch, later)
            self.assertEqual({c.kind: c for c in followups(db, lead.key())}, results)
            self.assertEqual(persistence_packet(db, lead, later).facts, audit.facts[4:])

    def test_no_filled_forecast_and_consistent_windows(self):
        result = actual_only(self.rows, END, END)
        self.assertEqual(result.direction, "low")
        self.assertEqual(result.missingForecast, [END])
        self.assertTrue(all(w.changePct == -12 for w in result.windows))
        self.assertIsNone(actual_only(self.rows, END, END + 6 * HOUR))
        self.assertIsNone(actual_only(self.rows, END, END - HOUR))
        del self.rows[END - HOUR]["D"]
        self.assertIsNone(actual_only(self.rows, END, END))

    def test_no_outlier_classification_on_short_or_noisy_history(self):
        self.rows[END - timedelta(days=7)]["D"] = 200000
        self.rows[END - timedelta(days=14)]["D"] = 200000
        self.assertEqual(actual_only(self.rows, END, END).direction, "flat")
        for days in (7, 14):
            del self.rows[END - timedelta(days=days)]
        self.assertIsNone(actual_only(self.rows, END, END))

    def test_early_then_weather_and_late_forecast_do_not_rewrite_primary_facts(self):
        signal = load_signal(self.rows, END)
        with self.store.connect() as db:
            retain_hours(db, END, grid=self.rows)
            early = watch(db, signal, END)
            self.assertEqual(early.level, "watch")
            _merge(db, [early], {}, END)
            self.assertFalse(list(check(early, self.rows, END)))
            _store(db, "weather", END, "ok", 12 * HOUR, Digest(temperatures=readings(reports())))
            combined = watch(db, signal, END)
            self.assertEqual(combined.level, "priority")
            _merge(db, [combined], {}, END + HOUR)
            self.assertEqual([item[0] for item in tracked_rows(db, END + HOUR)], [combined.key()])
            self.assertIsNone(combined.packet.evidence_issue(END))
            self.assertEqual(watch(db, signal, END + HOUR).key(), combined.key())
            self.assertEqual(db.execute("SELECT count(*) FROM radar_event WHERE closed IS NULL").fetchone(), (1,))
            self.assertEqual(next(daily_rows(db, END, 17)).value, -12)
            self.rows[END]["DF"] = 100000
            followup, = check(combined, self.rows, END + HOUR)
            self.assertEqual(followup.outcome, "support")
            for i in (0, 6, 13, 17):
                packet = combined.packet.model_copy(deep=True)
                packet.facts[i].basis = "private"
                self.assertIsNotNone(packet.evidence_issue(END))
            self.assertIsNone(actual_only(self.rows, END, END))

    def test_shape_separates_shared_shift_from_late_acceleration_and_rejects_repeats(self):
        from backend.research_agent_queue import prepare
        from backend.research_grid_sensitivity import capture, read
        from backend.research_load_shape import LoadShape, split
        from backend.research_public import FeedBatch
        from backend.research_radar_store import acquire
        token = acquire(self.store, END)
        for i, item in enumerate(self.rows.values()):
            item["D"] += i % 2
        with self.store.connect() as db:
            retain_hours(db, END, grid=self.rows)
            signal = load_signal(self.rows, END)
            _store(db, "grid", END, "ok", 4 * HOUR, Digest(grid=signal))
            _store(db, "weather", END, "ok", 12 * HOUR, Digest(temperatures=readings(reports())))
            lead = watch(db, signal, END)
            _merge(db, [lead], {}, END)
            capture(db, lead, END, END, self.rows)
            shape = read(db, lead, END, END).shape
            self.assertEqual((shape.lastPct, shape.earlierPct, shape.shapePct), (-12, -12, 0))
            self.assertTrue(shape.matches(lead.packet))
            self.assertEqual(LoadShape.model_validate_json(shape.model_dump_json()), shape)
            agent = prepare(self.store, FeedBatch(self.store, db, END), token, lambda: END, lead, END)
        self.assertIn("shapeRule", agent.prompt)
        self.assertEqual(agent.exchange("evidence", "pjmShape")["status"], "not_available")
        result = agent.exchange("sensitivity", "pjmShape")
        self.assertEqual((result["watchable"], len(result["facts"])), ([], 3))
        self.assertEqual(agent.steps[0].loadShape, shape)
        self.assertEqual(agent.exchange("sensitivity", "pjmShape")["status"], "not_available")
        dates = [r.through for r in shape.windows]
        raw = [88000, 88001] * 12 + [100000, 100001] * 48
        raw[0] = 60000
        self.assertEqual(split(dates, raw).position, "below")
        raw[0] = 110000
        self.assertEqual(split(dates, raw).position, "above")
        raw[0] = raw[1]
        self.assertIsNone(split(dates, raw))
        changed = shape.model_dump()
        changed["windows"][0]["earlierMWh"] += 100
        with self.assertRaises(ValueError):
            LoadShape.model_validate(changed)

    def test_sensitivity_uses_only_pre_alert_grid_and_survives_revisions(self):
        from backend.research_grid_sensitivity import capture, read
        with self.store.connect() as db:
            for i in range(24):
                self.rows[END - (7*24+i)*HOUR]["D"] = 92000
            retain_hours(db, END, grid=self.rows)
            signal = load_signal(self.rows, END)
            _store(db, "weather", END, "ok", 12 * HOUR, Digest(temperatures=readings(reports())))
            lead = watch(db, signal, END)
            self.assertEqual(lead.level, "priority")
            _merge(db, [lead], {}, END)
            _store(db, "grid", END + HOUR, "ok", 4 * HOUR, Digest(grid=signal))
            capture(db, lead, END, END + HOUR, self.rows)
            self.assertIsNone(read(db, lead, END, END + HOUR))
            _store(db, "grid", END, "ok", 4 * HOUR, Digest(grid=signal))
            capture(db, lead, END, END, self.rows)
            initial = read(db, lead, END, END)
            self.assertEqual(initial.retained, 4)
            self.assertEqual(len(initial.cases), 4)
            self.assertTrue(all(len(c.windows) == 3 for c in initial.cases))
            self.rows[END]["D"] = 120000
            retain_hours(db, END + HOUR, grid=self.rows)
            capture(db, lead, END, END + HOUR, self.rows)
            self.assertEqual(read(db, lead, END, END + HOUR), initial)
