from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

from backend.research_agent_queue import _eligible
from backend.research_chip_market import IndexPair, Tape, shift
from backend.research_claude import ClaudeError, ClaudeReading, _validate_citations
from backend.research_public import FeedBatch, reserve_csv
from backend.research_radar import _merge
from backend.research_radar_feeds import Digest, _store
from backend.research_store import ResearchStore
from backend.research_weekly import StudyLink, consistent, facts, next_open, signal, valid
from backend.tests.test_research_cftc import samples, parse
from backend.tests.test_research_chip_market import END
from backend.tests.test_research_claude import result
from backend.tests.test_research_reserves import data


class WeekTest(TestCase):
    def setUp(self):
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.db = self.enterContext(self.store.connect())
        self.batch = FeedBatch(self.store, self.db, END)
        stamp = END.isoformat()
        rows = [IndexPair(day=shift(END.date(), i - 105), sox=900+i, ndx=1800+i) for i in range(106)]
        _store(self.db, "chips", END, "ok", timedelta(days=1), Digest(tape=Tape(rows=rows)))
        for key, feed in [("h41", reserve_csv(data(), END.date())),
                          ("cftc", parse(samples([16, 14, 8]), END.date()))]:
            self.db.execute("INSERT INTO public_research_feed VALUES (?,?,?,'ok',?,?)",
                            (key, stamp, stamp, stamp, feed.model_dump_json()))
        self.links = [StudyLink(topic=key, report=str(i)*32, verdict="unresolved")
                      for i, key in enumerate(("positions", "reserves"))]

    def test_needs_two_published_sources_and_one_issue_per_close(self):
        self.assertIsNone(signal(self.batch, END))
        with patch("backend.research_weekly._sources", return_value=self.links[:1]):
            self.assertIsNone(signal(self.batch, END))
        with patch("backend.research_weekly._sources", return_value=self.links):
            lead = signal(self.batch, END)
            self.assertTrue(consistent(lead, END))
            self.assertTrue(_eligible(lead, next_open(END.date())))
            self.assertFalse(_eligible(lead, END + timedelta(days=11)))
            self.assertIsNone(signal(self.batch, END - timedelta(hours=1)))
            self.assertIsNone(signal(self.batch, next_open(END.date())))
            _merge(self.db, [lead], {}, END)
            self.assertEqual(signal(self.batch, END), lead)
            self.db.execute("UPDATE radar_event SET call_id=?", ("a"*32,))
            self.assertIsNone(signal(self.batch, END))
            self.db.execute("UPDATE radar_event SET call_id=NULL")
            self.db.execute("UPDATE radar_source SET state='failed' WHERE source='chips'")
            self.assertIsNone(signal(self.batch, END))

    def test_every_operand_is_bound_and_no_missing_citations(self):
        with patch("backend.research_weekly._sources", return_value=self.links):
            packet = signal(self.batch, END).packet
        self.assertEqual(packet.facts[4].value, 2)
        self.assertEqual(packet.facts[4].start, date(2026, 12, 14))
        self.assertIsNone(packet.evidence_issue(END))
        for i in range(16):
            altered = packet.model_copy(deep=True)
            altered.facts[i].value += 1
            self.assertIsNotNone(altered.evidence_issue(END))
        raw = result()["structured_output"]
        raw["observation"].update(refs=[f"E{i}" for i in range(1, 7)])
        _validate_citations(ClaudeReading.model_validate(raw), packet)
        raw["observation"]["refs"].pop()
        with self.assertRaises(ClaudeError):
            _validate_citations(ClaudeReading.model_validate(raw), packet)

    def test_next_week_uses_post_notice_closes_and_exact_rate_dates(self):
        from backend.research_weekly import follow, next_window
        from backend.research_radar_tracking import questions
        from backend.tests.test_research_funding import study_for
        from backend.research_chip_market import needed
        with patch("backend.research_weekly._sources", return_value=self.links):
            lead = signal(self.batch, END)
        _merge(self.db, [lead], {}, END)
        first, last, intervals = next_window(END.date())
        self.assertEqual((first.day, last.day, intervals), (21, 24, 3))
        self.assertEqual(list(questions(lead))[0][0], "weekFunding")
        now = END + timedelta(days=7)
        self.assertTrue(needed(self.db, now))
        rows = [IndexPair(day=shift(last, i-59), sox=100, ndx=110) for i in range(60)]
        rows[-1].sox += 1
        tape = Tape(rows=rows)
        for spread, outcome in ((1, "support"), (2, "mixed"), (3, "challenge")):
            funding = study_for([2, 2, 2, spread], now.date())
            check, = follow(lead, END, now, tape, funding)
            self.assertEqual(check.outcome, outcome)
        self.assertFalse(list(follow(lead, END, now, tape, study_for([1], last))))
        self.assertFalse(list(follow(lead, END, END, tape, funding)))
        self.assertFalse(list(follow(lead, next_open(END.date()), now, tape, funding)))
        rows[-1].sox -= 2
        check, = follow(lead, END, now, Tape(rows=rows), study_for([1], now.date()))
        self.assertEqual(check.outcome, "challenge")

    def test_shortened_week_uses_the_actual_close_and_no_roll_forward(self):
        first = IndexPair(day=END.date(), sox=100, ndx=100)
        last = IndexPair(day=date(2026, 12, 24), sox=101, ndx=102)
        args = (date(2026, 12, 23), [100, 90], date(2026, 12, 21), date(2026, 12, 23), [40, 50], [1, 2])
        rows = facts(first, last, *args)
        self.assertTrue(valid(rows))
        self.assertEqual(rows[2].value, -1)
        with self.assertRaises(ValueError):
            facts(first, last.model_copy(update={"day": date(2026, 12, 23)}), *args)
