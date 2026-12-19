from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend.market import equity_calendar
from backend.research_agent_queue import prepare
from backend.research_chip_market import IndexPair, Tape
from backend.research_chip_signal import signal as price_signal
from backend.research_claude import ClaudeError, Packet
from backend.research_public import FeedBatch, PublicBatch, RealYieldDay, reserve_csv
from backend.research_radar import _merge
from backend.research_radar_feeds import _store, Digest
from backend.research_radar_signals import capital
from backend.research_radar_store import acquire
from backend.research_rate_transmission import context, signal
from backend.research_rates import TreasuryDay
from backend.research_reserve_funding import capture
from backend.research_reserves import SUBJECT
from backend.research_store import ResearchStore
from backend.tests.test_research_chip_market import END
from backend.tests.test_research_claude import result
from backend.tests.test_research_funding import study_for
from backend.tests.test_research_reserves import data


class ResearchConnectionTest(TestCase):
    def setUp(self):
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        days = equity_calendar(2026).sessions_in_range("2026-06-16", END.date())[-106:]
        rows = [IndexPair(day=d.date(), sox=100, ndx=100) for d in days]
        rows[-1].sox, rows[-2].sox = 105, 108
        market = price_signal(Tape(rows=rows), END)
        body = data().replace(b"2026-12-16,6749679,2919473.0", b"2026-12-16,6749679,2819473.0")
        bank = capital("reserves", Packet(subject=SUBJECT, focus="reserves", demo=False,
                                        facts=reserve_csv(body, END.date()).facts))
        with self.store.connect() as db:
            _merge(db, [market, bank], {}, END)
            stamp = END.isoformat()
            for i, event in enumerate([market, bank]):
                call = str(i + 1)*32
                db.execute("INSERT INTO radar_agent_run(id,event,started,parent,mode,published) VALUES(?,?,?,?,'automatic',?)",
                           (call, event.key(), stamp, "0"*32 if i else None, stamp))
                db.execute("INSERT INTO claude_research_call VALUES(?,?,?,0,0,'ok',?,?)",
                           (call, call, stamp, "not-a-transcript", event.packet.model_dump_json()))
            funding = study_for([3, 2])
            capture(db, bank, END, funding, END)
            _store(db, "funding", END, "ok", timedelta(days=1), Digest(funding=funding))
            for key in ("treasury", "tips"):
                batch = PublicBatch(facts=[], fingerprint=key)
                if key == "tips":
                    batch.tips = [RealYieldDay(sessionDate=d.date(), realPct=3 if d != days[-1] else 3.05)
                                  for d in days[-25:]]
                else:
                    batch.rates = [TreasuryDay(sessionDate=d.date(), twoYearPct=3.5, tenYearPct=5) for d in days[-25:]]
                db.execute("INSERT INTO public_research_feed VALUES (?,?,?,'ok',?,?)",
                           (key, stamp, stamp, stamp, batch.model_dump_json()))
        self.token = acquire(self.store, END)

    def test_reports_must_verify_before_a_joint_study_can_open(self):
        with self.store.connect() as db:
            db.execute("BEGIN")
            batch = FeedBatch(self.store, db, END)
            self.assertIsNone(signal(self.store, batch, END))
            saved = SimpleNamespace(createdAt=END, agent=True)
            with patch("backend.research_rate_transmission.read_saved", return_value=(None, saved, None)):
                lead = signal(self.store, batch, END)
                self.assertIsNotNone(lead)
                self.assertEqual(lead.linkedResearch.reserveReport, "2"*32)
                agent = prepare(self.store, batch, self.token, lambda: END, lead, END)
                self.assertNotIn("2"*32, agent.prompt)
                self.assertIn("crossRule", agent.prompt)
                self.assertIsNone(signal(self.store, batch, END + timedelta(days=6)))
                db.execute("DELETE FROM radar_reserve_funding")
                self.assertIsNone(context(db, lead.linkedResearch, lead.packet, END))
        joint = agent.exchange("evidence", "rateBridge")
        self.assertEqual(joint["watchable"], [])
        self.assertEqual([f["value"] for f in joint["facts"]], [5, 0, -100000, 1])
        self.assertEqual(agent.exchange("evidence", "funding")["watchable"][:3], ["X5", "X6", "X7"])
        payload = result(num_turns=4)
        payload["structured_output"].update(
            observation={"text": "实际收益率上行。", "refs": ["E7", "E8", "E9"]},
            comparison={"text": "半导体相对领先，周三数据期间不同。", "refs": ["E8", "X1", "X2", "X3", "X4", "X7"]},
            verdict="unresolved", watchRef="X7", trigger="increase")
        agent.finish(payload)
        payload["structured_output"]["comparison"]["refs"].remove("X4")
        with self.assertRaises(ClaudeError):
            agent.finish(payload)

    def test_followup_needs_identical_dates_and_keeps_first_verified_result(self):
        from backend.research_chip_market import close, shift
        from backend.research_radar_followup import followups, record_followups
        from backend.research_radar_tracking import track
        from backend.research_rate_transmission import follow

        start = END.date()
        end = shift(start, 5)
        later = close(end) + timedelta(days=1)
        saved = SimpleNamespace(createdAt=END, agent=True)
        days = equity_calendar(2026).sessions_in_range("2026-06-16", end)[-80:]
        tape = Tape(rows=[IndexPair(day=d.date(), sox=105 if d.date() == start else 100, ndx=100) for d in days])
        study = study_for([9], later.date())
        with self.store.connect() as db, patch("backend.research_rate_transmission.read_saved",
                                               return_value=(None, saved, None)):
            db.execute("BEGIN")
            lead = signal(self.store, FeedBatch(self.store, db, END), END)
            _merge(db, [lead], {}, END)
            initial = track(lead, END, False, [], END)
            self.assertEqual(initial.steps[0].targetAt, close(end))
            for key in ("treasury", "tips"):
                data = PublicBatch(facts=[], fingerprint=key)
                if key == "tips":
                    data.tips = [RealYieldDay(sessionDate=start, realPct=3.05), RealYieldDay(sessionDate=end, realPct=3.12)]
                else:
                    data.rates = [TreasuryDay(sessionDate=d, twoYearPct=4, tenYearPct=5) for d in (start, end)]
                stamp = later.isoformat()
                db.execute("INSERT OR REPLACE INTO public_research_feed VALUES (?,?,?,'ok',?,?)",
                           (key, stamp, stamp, stamp, data.model_dump_json()))
            batch = FeedBatch(self.store, db, later)
            def evaluate(values):
                return list(follow(db, batch, lead, END, later, tape, values))
            self.assertEqual(evaluate(study_for([9], end)), [])
            self.assertEqual(evaluate(study_for([2], later.date()))[0].outcome, "mixed")
            tape.rows[-1].sox = 110
            self.assertEqual(evaluate(study)[0].outcome, "challenge")
            tape.rows[-6].sox = 104
            self.assertEqual(evaluate(study), [])
            tape.rows[-6].sox = 105
            tape.rows[-1].sox = 100
            _store(db, "chips", later, "ok", timedelta(days=1), Digest(tape=tape))
            _store(db, "funding", later, "ok", timedelta(days=1), Digest(funding=study))
            record_followups(db, batch, later)
            tape.rows[-1].sox = 108
            _store(db, "chips", later, "ok", timedelta(days=1), Digest(tape=tape))
            record_followups(db, batch, later)
            check, = followups(db, lead.key())
            self.assertEqual((check.kind, check.outcome, check.through), ("transmission5", "support", close(end)))
            self.assertIn("实际收益率变化 +7 bp", check.text)
