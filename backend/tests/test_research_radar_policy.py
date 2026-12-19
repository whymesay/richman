from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase

from backend.research_fomc import statement_url
from backend.research_public import RealYieldDay
from backend.research_radar_feeds import Headline
from backend.research_radar_followup import statement_check
from backend.research_radar_policy import assessment, build, statement_day
from backend.research_radar_signals import news
from backend.research_rates import TreasuryDay


AT = datetime(2026, 12, 9, 19, tzinfo=UTC)
NOW = AT + timedelta(days=10)
DAY = AT.date()


def sample():
    return Headline(title="Federal Reserve issues FOMC statement", at=AT, url=statement_url(DAY), updatedOnly=False)


def series():
    days = [DAY + timedelta(days=i) for i in (-1, 0, 1, 2, 5, 6, 7)]
    rates = [TreasuryDay(sessionDate=d, twoYearPct=v, tenYearPct=4+i*.01)
             for i, (d, v) in enumerate(zip(days, [4, 4.1, 4.08, 4.07, 4.04, 4.05, 4.03]))]
    tips = [RealYieldDay(sessionDate=d, realPct=2+i*.02) for i, d in enumerate(days)]
    return rates, tips


class StatementTest(TestCase):
    def test_trusted_published_entry_uses_verified_date_and_type(self):
        item = sample()
        self.assertEqual(statement_day(item, AT), DAY)
        self.assertEqual(news("fed", item, AT).topic, "fedStatement")
        self.assertIsNone(news("fed", item, NOW))
        for change in [{"updatedOnly": True}, {"url": statement_url(DAY).replace("a.htm", "b.htm")},
                       {"at": AT - timedelta(days=1)}, {"title": "FOMC minutes"}]:
            self.assertIsNone(statement_day(item.model_copy(update=change), NOW))

    def test_only_completed_dates_and_no_gap_bridging(self):
        rates, tips = series()
        pulse = build(AT, rates, tips, NOW)
        self.assertEqual(pulse.intervals, 5)
        self.assertEqual(pulse.window.sameDay.twoYearBp, 10)
        self.assertEqual(pulse.window.afterFive.realTenYearBp, 12)
        self.assertEqual(pulse.window.followingFive.twoYearBp, -7)
        self.assertEqual(assessment(pulse.window), "challenge")
        self.assertEqual(build(AT, rates, tips, AT + timedelta(days=7)).intervals, 4)
        self.assertIsNone(build(AT, rates, tips[1:], NOW).window)
        self.assertIsNone(build(AT, rates, tips + tips[:1], NOW).window)
        del tips[4]
        self.assertEqual(build(AT, rates, tips, NOW).intervals, 2)

    def test_followup_after_five_and_no_historical_overlay(self):
        rates, tips = series()
        cached = SimpleNamespace(historicalImport=False, historicalExtract=False, rates=rates, tips=tips)
        view = SimpleNamespace(state="ok", fetchedAt=NOW, batch=cached)
        batch = SimpleNamespace(store=None, get=lambda *_: (None, view))
        lead = news("fed", sample(), AT)
        check, = statement_check(lead, batch, NOW)
        self.assertEqual((check.outcome, check.kind), ("challenge", "policy5"))
        cached.historicalImport = True
        self.assertFalse(list(statement_check(lead, batch, NOW)))


class PolicySplitTest(TestCase):
    def setUp(self):
        from backend.research_funding import parse_funding
        from backend.research_radar_feeds import _store, Digest
        from backend.research_store import ResearchStore
        from backend.tests.test_research_funding import sample as history
        store = ResearchStore(None)
        self.addCleanup(store.close)
        db = self.enterContext(store.connect())
        rates, tips = series()
        rates[-1].twoYearPct = 4.13
        self.view = SimpleNamespace(state="ok", fetchedAt=NOW, batch=SimpleNamespace(
            historicalImport=False, historicalExtract=False, rates=rates, tips=tips))
        self.batch = SimpleNamespace(db=db, store=store, get=lambda *_: (None, self.view))
        levels = {d: (4 if d <= DAY else 3.75) for d in history([0])}
        funding = parse_funding({d: n+.02 for d, n in levels.items()}, levels, NOW.date())
        _store(db, "fed", NOW, "ok", timedelta(days=1), Digest(headlines=[sample()]))
        _store(db, "funding", NOW, "ok", timedelta(days=1), Digest(funding=funding))

    def test_requires_same_effective_days_and_disallows_repricing_a_revision(self):
        from backend.research_policy_split import signal
        from backend.research_radar import _merge
        lead = signal(self.batch, NOW)
        self.assertEqual(lead.policyFunding.moves(), (13, -25, -25, 0))
        self.assertEqual(lead.packet.focus, "policyPath")
        self.assertEqual(lead.policyFunding.evidence().facts[-1].value, 0)
        self.view.batch.historicalImport = True
        self.assertIsNone(signal(self.batch, NOW))
        self.view.batch.historicalImport = False
        original = self.view.batch.tips.pop(3)
        self.assertIsNone(signal(self.batch, NOW))
        self.view.batch.tips.insert(3, original)
        _merge(self.batch.db, [lead], {}, NOW)
        self.assertEqual(signal(self.batch, NOW), lead)
        self.view.batch.rates[-1].twoYearPct = 4.15
        self.assertIsNone(signal(self.batch, NOW))

    def test_statement_document_only_for_recent_validated_radar_packet(self):
        from backend.research_agent_web import options
        from backend.research_policy_split import signal
        lead = signal(self.batch, NOW)
        catalog = {"policyBridge": lead.policyFunding.evidence()}
        packet = lead.packet
        doc, = options(packet, catalog, NOW)
        self.assertEqual((doc.topic, doc.provider, doc.url), ("fomcOfficial", "fed", sample().url))
        self.assertEqual(options(packet, {}, NOW), [])
        self.assertEqual(options(packet, catalog, AT + timedelta(days=21)), [])
        packet.facts[0].filed += timedelta(days=1)
        self.assertEqual(options(packet, catalog, NOW), [])

    def test_next_five_completed_dates_after_open_and_revised_anchor(self):
        from backend.research_policy_split import signal, follow
        lead = signal(self.batch, NOW)
        rows = self.view.batch
        future = NOW + timedelta(days=12)
        self.view.fetchedAt = future
        for i in (-2, -1, 2, 3, 4, 5):
            day = NOW.date() + timedelta(days=i)
            rows.tips.append(RealYieldDay(sessionDate=day, realPct=2.02))
            rows.rates.append(TreasuryDay(sessionDate=day, twoYearPct=4, tenYearPct=4.08))
        from backend.research_policy_split import reversal
        nominal, = follow(lead, NOW, self.batch, future)
        self.assertEqual(nominal.kind, "nominal5")
        self.assertEqual(nominal.outcome, "support")
        wall = reversal(lead, NOW, self.batch, future)
        self.assertEqual([p.beforeDiscovery for p in wall.points], [True, True, False, False, False])
        self.assertEqual(wall.points[0].gapBp, 8)
        day = NOW.date() + timedelta(days=9)
        rows.tips.append(RealYieldDay(sessionDate=day, realPct=1.95))
        rows.rates.append(TreasuryDay(sessionDate=day, twoYearPct=4, tenYearPct=4.08))
        _, check = follow(lead, NOW, self.batch, future)
        self.assertEqual((check.outcome, check.through.date()), ("challenge", day))
        rows.tips[0].realPct -= .01
        amended, real = follow(lead, NOW, self.batch, future)
        self.assertEqual(real.outcome, "mixed")
        self.assertEqual(reversal(lead, NOW, self.batch, future).points, [])
        self.assertEqual(amended.outcome, "mixed")
