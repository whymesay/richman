from datetime import UTC, date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from backend.research_claude import ClaudeError, ClaudeReading, Packet, _validate_citations
from backend.research_policy_path import SUBJECT, completed_windows, policy_path, valid_policy_path
from backend.research_public import FeedReads, PublicBatch, RealYieldDay, refresh_feed
from backend.research_public_packets import public_packet
from backend.research_rates import TreasuryDay
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import result


NOW = datetime(2026, 12, 18, tzinfo=UTC)
DATES = [date(2026, 11, 1) + timedelta(days=i) for i in range(40)]
RATES = [TreasuryDay(sessionDate=day, twoYearPct=3, tenYearPct=4 + (i % 4) / 100) for i, day in enumerate(DATES)]
TIPS = [RealYieldDay(sessionDate=day, realPct=1 + i / 100) for i, day in enumerate(DATES)]


class PolicyPathTest(TestCase):
    def test_uses_disjoint_windows_newest_first_and_closed_metadata(self):
        rows, notes = completed_windows(DATES[1::10], RATES, TIPS)
        self.assertFalse(notes)
        self.assertEqual(len(rows), 36)
        self.assertEqual([r.date for r in rows[::12]], [DATES[i] for i in (30, 20, 10)])
        self.assertEqual([f.value for f in rows[6:12]], [1, 1, 0, -3, 5, -8])
        self.assertEqual(rows[6].date, rows[9].start)
        self.assertTrue(valid_policy_path(rows))
        for i, row in enumerate(rows):
            for update in (dict(value=row.value + .1), dict(label="other"), dict(filed=DATES[0]),
                           dict(url="https://example.org/"), dict(source="unverified")):
                changed = [*rows[:i], row.model_copy(update=update), *rows[i + 1:]]
                self.assertFalse(valid_policy_path(changed), (i, update))
        for changed in [rows[:-1], rows + rows[:12], rows[:12] * 2, rows[12:] + rows[:12]]:
            self.assertFalse(valid_policy_path(changed))

    def test_missing_unpaired_or_overlapping_observations_do_not_shift_the_endpoint(self):
        days = [DATES[1], DATES[31]]
        for i in range(30, 37):
            reduced = [*TIPS[:i], *TIPS[i + 1:]]
            rows, notes = completed_windows(days, RATES, reduced)
            self.assertFalse(rows)
            self.assertTrue(notes)
        for bad in (TIPS + TIPS[:1], []):
            self.assertFalse(completed_windows(days, RATES, bad)[0])
        self.assertFalse(completed_windows(days, RATES + RATES[-1:], TIPS)[0])
        rows, notes = completed_windows([DATES[1], DATES[4]], RATES, TIPS)
        self.assertEqual(len(rows), 12)
        self.assertIn("重叠", str(notes))
        rows, notes = completed_windows([DATES[1], DATES[-1]], RATES, TIPS)
        self.assertEqual((len(rows), rows[2].date), (12, DATES[1]))
        self.assertIn("尚未集齐", str(notes))

    def test_only_latest_complete_split_can_back_the_main_claim(self):
        rows, _ = completed_windows(DATES[1::10], RATES, TIPS)
        packet = Packet(facts=rows, subject=SUBJECT, focus="policyPath", demo=False)
        self.assertIsNone(packet.evidence_issue(NOW))
        self.assertLess(len(packet.prompt().encode()), 5200)
        self.assertNotIn("https", packet.prompt())
        payload = result()["structured_output"]
        for wrong in (range(1, 7), range(7, 12), range(19, 25), [7, 8, 9, 10, 11, 23]):
            payload["observation"]["refs"] = [f"E{i}" for i in wrong]
            with self.assertRaisesRegex(ClaudeError, "invalid_citations"):
                _validate_citations(ClaudeReading.model_validate(payload), packet)
        payload["observation"]["refs"] = [f"E{i}" for i in range(7, 13)]
        _validate_citations(ClaudeReading.model_validate(payload), packet)

    def test_store_and_mcp_use_only_the_three_archived_sources(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        with patch("backend.research_public.fetch_public") as fetch:
            for key, data in (("treasury", dict(rates=RATES)), ("fomc", dict(meetings=DATES[1::10])),
                              ("tips", dict(tips=TIPS))):
                fetch.return_value = PublicBatch(facts=[], fingerprint="test", **data)
                refresh_feed(store, key, NOW)
            fetch.reset_mock()
            reads = FeedReads(NOW)
            facts, _ = policy_path(store, reads)
            self.assertEqual(set(reads.rows), {"treasury", "tips", "fomc"})
            state, packet = public_packet(store, "policyPath", NOW)
            self.assertEqual(state, "ok")
            self.assertEqual(packet.facts, facts)
            with store.connect() as db:
                db.execute("UPDATE public_research_feed SET state='unavailable' WHERE source_key='tips'")
            self.assertEqual(public_packet(store, "policyPath", NOW), ("empty", None))
            self.assertFalse(policy_path(store, FeedReads(NOW))[0])
            fetch.assert_not_called()
