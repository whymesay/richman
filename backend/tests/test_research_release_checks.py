from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase

from backend.research_chip_market import IndexPair, anchor, close, shift, DELAY
from backend.research_public import PublicBatch, PublicFact
from backend.research_radar import _merge
from backend.research_radar_feeds import Digest, Headline
from backend.research_radar_followup import tracked_rows
from backend.research_radar_tracking import questions
from backend.research_rates import TreasuryDay
from backend.research_release_checks import early_leads, filing_window, follow, rates_window, releases, sector_window
from backend.research_store import ResearchStore
from backend.tests.test_research_radar_policy import sample, AT, NOW


def notice(title="NVIDIA expands manufacturing", suffix="a", at=AT):
    return Headline(title=title, url="https://nvidianews.nvidia.com/news/" + suffix, at=at, updatedOnly=False)


def verified(data, when=NOW):
    return SimpleNamespace(batch=data, state="ok", fetchedAt=when)


class ReleaseTest(TestCase):
    def test_combines_simultaneous_headlines_and_keeps_local_after_expiry(self):
        one, two = notice(), notice("NVIDIA expands data centers", "b")
        updated = notice(suffix="c").model_copy(update={"updatedOnly": True})
        doc = Digest(headlines=[one, two, one, updated, notice(suffix="d", at=NOW)])
        self.assertEqual(releases("nvda", doc, AT), [(AT, [one, two])])
        lead, = early_leads("nvda", doc, AT, set())
        self.assertIsNone(lead.packet)
        self.assertIn(two.title, lead.observation)
        self.assertEqual({q[0] for q in questions(lead)}, {"noticeMarket", "noticeFiling"})
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            _merge(db, [lead], {}, AT)
            partial, = early_leads("nvda", Digest(headlines=[one]), AT + timedelta(hours=1), set())
            self.assertEqual(_merge(db, [partial], {}, AT + timedelta(hours=1)), [])
            _merge(db, [], {}, NOW)
            self.assertEqual([r[0] for r in tracked_rows(db, NOW)], [lead.key()])
        self.assertEqual(list(early_leads("nvda", doc, AT, {one.url, two.url})), [])
        forecast = sample().model_copy(update={"title": "Federal Reserve Board and Federal Open Market Committee release economic projections",
                                               "url": sample().url.replace("a.htm", "b.htm")})
        self.assertEqual(list(early_leads("fed", Digest(headlines=[sample(), forecast]), AT, set())), [])

    def test_does_not_backfill_market_move_before_discovery(self):
        lead, = early_leads("nvda", Digest(headlines=[notice()]), AT, set())
        start = anchor(AT)
        tape = SimpleNamespace(rows=[IndexPair(day=shift(start, i), sox=100 + i, ndx=200) for i in range(8)])
        due = close(shift(start, 5)) + DELAY
        self.assertIsNone(sector_window(AT, tape, due - timedelta(seconds=1)))
        self.assertIn("+5.00", sector_window(AT, tape, due).text)
        opened = close(start)
        later = close(shift(start, 6)) + DELAY
        done = {(lead.key(), "noticeFiling")}
        self.assertEqual(list(follow(lead, opened, None, tape, done, due)), [])
        step, = follow(lead, opened, None, tape, done, later)
        self.assertEqual(step.outcome, "mixed")
        self.assertEqual(step.through, close(shift(start, 6)))
        done.add((lead.key(), step.kind))
        self.assertFalse(list(follow(lead, opened, None, tape, done, later)))
        del tape.rows[2]
        self.assertIsNone(sector_window(AT, tape, later))

    def test_policy_requires_quotes_after_publication_day(self):
        minute = sample().model_copy(update={"title": "Minutes of the Federal Open Market Committee, November",
                                             "url": "https://www.federalreserve.gov/example"})
        lead, = early_leads("fed", Digest(headlines=[minute]), AT, set())
        self.assertEqual(lead.topic, "policyNotice")
        rates = [TreasuryDay(sessionDate=shift(AT.date(), i), twoYearPct=4 + i/100, tenYearPct=5)
                 for i in range(7)]
        view = verified(PublicBatch(fingerprint="rates", facts=[], rates=rates))
        self.assertIn("+5.0 bp", rates_window(AT, view, NOW).text)
        view.batch.rates.pop()
        self.assertIsNone(rates_window(AT, view, NOW))

    def test_results_need_one_filing_with_same_quarter_comparator(self):
        day = AT.date()
        facts = [PublicFact(label=label, date=day - timedelta(days=i*365), value=v - 10*i,
                            filed=day + timedelta(days=4), unit="USD", basis="英伟达公告 · 单季",
                            source="nvidia_ir", url=notice().url)
                 for i in (0, 1) for label, v in (("营业收入", 110), ("经营现金流", 15))]
        view = verified(PublicBatch(fingerprint="quarter", facts=facts))
        self.assertIsNone(filing_window(AT, view, NOW))
        self.assertIn("+10.00%", filing_window(AT - timedelta(days=10), view, NOW).text)
        view.batch.facts[3].filed = day - timedelta(days=350)
        self.assertIsNone(filing_window(AT - timedelta(days=10), view, NOW))
        view.batch.facts[3].filed = day + timedelta(days=4)
        view.batch.facts[1].basis = "年初至今"
        self.assertIsNone(filing_window(AT - timedelta(days=10), view, NOW))
