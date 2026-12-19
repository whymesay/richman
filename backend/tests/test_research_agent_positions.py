from datetime import UTC, datetime
from types import SimpleNamespace
import unittest

from backend.research_agent import Investigation, collect, snapshot
from backend.research_agent_queue import providers_for
from backend.research_public import FeedBatch
from backend.research_radar import _merge
from backend.research_radar_api import _inbox
from backend.research_radar_followup import capital_check, record_followups, followups
from backend.research_radar_positions import read_review
from backend.research_radar_signals import capital
from backend.research_radar_store import acquire
from backend.research_store import ResearchStore
from backend.tests.test_research_cftc import parse, samples


class AgentPositionTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 15, 12, tzinfo=UTC)
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.token = acquire(self.store, self.now)

    def catalog(self, data):
        now = self.now
        stamp = now.isoformat()
        with self.store.connect() as db:
            FeedBatch(self.store, db, now)
            db.execute("INSERT OR REPLACE INTO public_research_feed VALUES ('cftc',?,?,'ok',?,?)",
                       (stamp, stamp, stamp, data.model_dump_json()))
            batch = FeedBatch(self.store, db, now)
            packet = snapshot(self.store, batch, "positions", now)
            catalog = collect(self.store, batch, "positions", now)
        return packet, catalog

    def test_position_sides_watch_and_history(self):
        raw = samples()
        for row in raw[:3]:
            row.update(lev_money_positions_long="12", lev_money_positions_short="108")
        packet, catalog = self.catalog(parse(raw))
        self.assertEqual(set(catalog), {"tff.133741", "tff.13874A", "tff.043602"})
        self.assertEqual(providers_for("tff.133741"), ("cftc",))
        session = Investigation(self.store, self.token, lambda: self.now, packet, catalog)
        data = session.exchange("evidence", "tff.133741")
        self.assertEqual([x["value"] for x in data["facts"]][-4:], [12, -8, 108, -7])
        self.assertEqual(data["watchable"], ["X1", "X3", "X5", "X7"])
        self.assertNotIn("url", str(data))
        rows = session.exchange("trajectory", "X5")
        self.assertEqual([f["value"] for f in rows["facts"]], [12, 20, 20])
        self.assertEqual(rows["watchable"], ["X5"])
        cross = Investigation(self.store, self.token, lambda: self.now, packet, {"positions": packet})
        latest = cross.exchange("evidence", "positions")
        self.assertEqual(len(latest["facts"]), 9)
        self.assertEqual(latest["facts"][-1]["value"], -1)
        self.assertEqual(len(cross.exchange("trajectory", "X7")["facts"]), 3)

    def test_only_matching_alert_can_explain_the_frozen_change(self):
        raw = samples()
        raw[0].update(lev_money_positions_long="46", lev_money_positions_short="101")
        data = parse(raw)
        packet, _ = self.catalog(data)
        lead = capital("positions", packet)
        check, = capital_check(lead, data, self.now)
        self.assertEqual((check.kind, check.outcome), ("positionSides", "mixed"))
        self.assertIn("多头 +26 张、空头 -14 张，净仓 +40 张", check.text)
        raw[0].update(asset_mgr_positions_long="117")
        self.assertEqual(list(capital_check(lead, parse(raw), self.now)), [])

    def test_watch_has_one_inbox_summary_without_a_new_call(self):
        raw = samples()
        raw[0].update(lev_money_positions_long="28")
        packet, _ = self.catalog(parse(raw))
        lead = capital("positions", packet)
        self.assertEqual(lead.level, "watch")
        engine = SimpleNamespace(now=lambda: self.now, radar_enabled=True)
        with self.store.connect() as db:
            _merge(db, [lead], {}, self.now)
            self.assertIsNone(_inbox(engine, db).latest[0].brief)
            batch = FeedBatch(self.store, db, self.now)
            for _ in range(2):
                record_followups(db, batch, self.now)
            notice, = _inbox(engine, db).latest
            self.assertEqual(notice.early, "review")
            self.assertIn("杠杆资金多头 +8 张", notice.brief.evidence)
            self.assertIsNone(notice.brief.review)
            self.assertEqual(notice.brief.assessment.undecided, 1)

    def test_capture_reversal_with_verified_same_contract_then_ignore_revisions(self):
        raw = samples()
        raw[0].update(lev_money_positions_long="28")
        packet, _ = self.catalog(parse(raw))
        lead = capital("positions", packet)
        old_time = self.now
        with self.store.connect() as db:
            _merge(db, [lead], {}, self.now)
        self.now = self.now.replace(day=18)
        latest = samples((16,)) + raw
        latest[0].update(lev_money_positions_long="29", lev_money_positions_short="119")
        self.catalog(parse(latest, self.now.date()))
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record_followups(db, FeedBatch(self.store, db, self.now), self.now)
            event = SimpleNamespace(id=lead.key(), lead=lead, checks=followups(db, lead.key()))
            review = read_review(db, event, self.now)
            self.assertIsNone(read_review(db, event, old_time))
            self.assertIn("空头 +4 张，净仓 -3 张", review.summary())
            self.assertIn("净仓变化反向", _inbox(SimpleNamespace(now=lambda: self.now, radar_enabled=True),
                                                 db).latest[0].title)
        latest[0].update(lev_money_positions_long="55")
        self.catalog(parse(latest, self.now.date()))
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record_followups(db, FeedBatch(self.store, db, self.now), self.now)
            self.assertEqual(read_review(db, event, self.now), review)
            event.checks = [c.model_copy(update={"outcome": "support"}) for c in event.checks]
            self.assertIsNone(read_review(db, event, self.now))

    def test_legacy_and_gap_do_not_create_side_changes(self):
        data = parse(samples((14, 1)))
        packet, catalog = self.catalog(data)
        self.assertEqual(len(catalog["tff.133741"].facts), 8)
        self.assertFalse(any(f.start for f in catalog["tff.133741"].facts))
        for series in data.positions:
            series.observations[-1].sides = None
        self.assertEqual(self.catalog(data)[1], {})

    def test_turn_requires_confirming_managers_and_prior_local_alert(self):
        from backend.research_position_turn import detect, linked, valid
        from backend.research_radar_signals import position_driver, screen
        from backend.research_claude import _parse, ClaudeError
        from backend.tests.test_research_claude import result

        raw = samples()
        raw[0].update(lev_money_positions_long="28")
        packet, _ = self.catalog(parse(raw))
        lead = capital("positions", packet)
        opened = self.now
        with self.store.connect() as db:
            _merge(db, [lead], {}, opened)
        self.now = opened.replace(day=18)
        latest = samples((16,)) + raw
        latest[0].update(lev_money_positions_long="25")
        self.catalog(parse(latest, self.now.date()))
        with self.store.connect() as db:
            db.execute("BEGIN")
            self.assertIsNone(detect(db, FeedBatch(self.store, db, self.now), self.now))
        latest[0].update(asset_mgr_positions_long="110")
        self.catalog(parse(latest, self.now.date()))
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            leads, endings, batch = screen(self.store, db, self.now)
            turn, = [l for l in leads if l.topic == "positions"]
            self.assertEqual(turn.packet.focus, "positionTurn")
            self.assertEqual(position_driver(turn.packet.facts)[2].value, -3)
            self.assertIn("部分抵消", turn.title)
            self.assertEqual(turn.level, "priority")
            self.assertIsNone(turn.packet.evidence_issue(self.now))
            _merge(db, leads, endings, self.now)
            record_followups(db, batch, self.now)
            self.assertEqual(detect(db, batch, self.now), turn)
            for source, stamp, target in [(lead, opened, turn), (turn, self.now, lead)]:
                ev = SimpleNamespace(id=source.key(), lead=source, openedAt=stamp)
                self.assertEqual(linked(db, ev, self.now).id, target.key())
            db.execute("DELETE FROM radar_event WHERE id=?", (lead.key(),))
            self.assertIsNone(detect(db, batch, self.now))
        edits = turn.packet.model_copy(deep=True)
        edits.facts[1].value += 1
        self.assertFalse(valid(edits.facts))
        response = result()
        with self.assertRaises(ClaudeError):
            _parse(response, turn.packet, "a"*32, self.now)
        response["structured_output"]["observation"]["refs"] = ["E14", "E7", "E4"]
        _parse(response, turn.packet, "a"*32, self.now)

    def test_zero_use_gateway_failure_requires_fresh_same_session_backdrop(self):
        import json
        from datetime import timedelta
        from backend.research_chip_market import parse_index, pair
        from backend.research_position_context import capture, read, recovery
        from backend.research_radar_calendar import cot_publication
        from backend.research_radar_feeds import Digest, _store
        from backend.research_radar_signals import screen
        from backend.tests.test_research_chip_market import report

        raw = samples()
        raw[0].update(lev_money_positions_long="28")
        initial, _ = self.catalog(parse(raw))
        with self.store.connect() as db:
            _merge(db, [capital("positions", initial)], {}, self.now)
        self.now = self.now.replace(day=19)
        latest = samples((16,)) + raw
        latest[0].update(lev_money_positions_long="25", asset_mgr_positions_long="110")
        self.catalog(parse(latest, self.now.date()))
        later = self.now + timedelta(minutes=5)
        tape = pair(*(parse_index(json.dumps(report(symbol)).encode(), symbol, later) for symbol in ("SOX", "NDX")))
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            leads, endings, _ = screen(self.store, db, self.now)
            lead = next(l for l in leads if l.topic == "positions")
            _merge(db, leads, endings, self.now)
            key, call = lead.key(), "b"*32
            started = self.now.isoformat()
            usage = json.dumps(dict(kind="attempt-v1", focus="positionTurn", inputs=0, outputs=0, read=0, write=0))
            db.execute("UPDATE radar_event SET model_state='failed',call_id=? WHERE id=?", (call, key))
            db.execute("INSERT INTO radar_agent_run(id,event,started,mode) VALUES(?,?,?,'automatic')", (call, key, started))
            db.execute("INSERT INTO claude_research_call VALUES(?,?,?,0,0,'claude_unavailable',?,NULL)",
                       (call, call, started, usage))
            for stamp in (self.now, later):
                _store(db, "chips", stamp, "ok", timedelta(days=1), Digest(tape=tape))
                capture(db, lead, self.now, later)
                if stamp == self.now:
                    self.assertIsNone(recovery(db, lead, later))
                    db.execute("DELETE FROM radar_position_context")
            snapshot = read(db, lead, self.now, later)
            self.assertEqual((snapshot.first.sessions, snapshot.second.sessions), (4, 2))
            self.assertEqual(snapshot.scheduledAt, datetime(2026, 12, 18, 20, 30, tzinfo=UTC))
            self.assertIsNone(cot_publication(self.now.replace(day=23).date()))
            self.assertEqual(recovery(db, lead, later)[0], call)
            for cost in (None, 1):
                db.execute("UPDATE claude_research_call SET actual_micros=?", (cost,))
                self.assertIsNone(recovery(db, lead, later))
            db.execute("UPDATE claude_research_call SET actual_micros=0,result=json_set(result,'$.inputs',1)")
            self.assertIsNone(recovery(db, lead, later))
            db.execute("UPDATE claude_research_call SET result=?", (usage,))
            next(r for r in tape.rows if r.day == snapshot.second.end).ndx += 1
            _store(db, "chips", later, "ok", timedelta(days=1), Digest(tape=tape))
            self.assertIsNone(recovery(db, lead, later))
            self.assertEqual(read(db, lead, self.now, later), snapshot)
