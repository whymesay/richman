from datetime import timedelta
from unittest import TestCase

from backend.research_cftc import FuturesSeries, PositionPoint
from backend.research_claude import Packet
from backend.research_etf import EtfQuarter
from backend.research_grid_replay import retain_hours
from backend.research_public import FeedBatch, PublicBatch, PublicFact, reserve_csv
from backend.research_radar import _merge
from backend.research_radar_followup import (capital_check, curve_check, etf_check, followups, funding_check, grid_check, issuer_check,
                                             record_followups, reserve_check)
from backend.research_radar_signals import capital, earnings, electricity, funding_lead, rates
from backend.research_rates import TreasuryDay
from backend.research_reserves import SUBJECT
from backend.research_store import ResearchStore
from backend.research_tic import SecurityFlow, TicMonth
from backend.tests.test_research_funding import DAY, study_for
from backend.tests.test_research_grid import HOUR, NOW, load_signal, series
from backend.tests.test_research_reserves import data, END


class FollowTest(TestCase):
    def test_grid_followup_preserves_first_outcome_and_marks_once(self):
        grid = series(6)
        lead = electricity(load_signal(grid, NOW))
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _merge(db, [lead], {}, NOW)
            db.execute("UPDATE radar_event SET seen=?", (NOW.isoformat(),))
            key = lead.key()
            stamp = NOW + 6 * HOUR
            for i in range(1, 7):
                grid[NOW + HOUR * i] = {"D": 100000, "DF": 100000}
            retain_hours(db, stamp, grid=grid)
            record_followups(db, FeedBatch(store, db, stamp), stamp)
            first = followups(db, key)
            self.assertEqual([(r.kind, r.outcome) for r in first], [("grid6", "challenge")])
            self.assertIsNone(db.execute("SELECT seen FROM radar_event").fetchone()[0])
            db.execute("UPDATE radar_event SET seen=?", (stamp.isoformat(),))
            for i in range(1, 7):
                grid[NOW + HOUR * i]["D"] = 87000
            retain_hours(db, stamp, grid=grid)
            record_followups(db, FeedBatch(store, db, stamp), stamp)
            self.assertEqual(followups(db, key), first)
            self.assertIsNotNone(db.execute("SELECT seen FROM radar_event").fetchone()[0])
            self.assertEqual(db.execute("SELECT count(*) FROM claude_research_call").fetchone()[0], 0)

    def test_grid_no_future_missing_or_disjoint_region(self):
        grid = series(6)
        lead = electricity(load_signal(grid, NOW))
        later = NOW + HOUR * 24
        grid[later] = {"D": 104000, "DF": 100000}
        self.assertEqual(list(grid_check(lead, grid, {}, NOW)), [])
        self.assertEqual(list(grid_check(lead, grid, {}, later)), [])

    def test_reserves_requires_ordered_adjacent_wednesdays(self):
        raw = data().replace(f"{END},6749679,2919473.0".encode(), f"{END},6749679,2800000".encode())
        batch = reserve_csv(raw, END)
        lead = capital("reserves", Packet(focus="reserves", subject=SUBJECT, facts=batch.facts, demo=False))
        initial = batch.reserves[-1]
        one = initial.model_copy(update={"asOf": END + timedelta(weeks=1), "reserves": 2700000, "treasury": 900000})
        two = initial.model_copy(update={"asOf": END + timedelta(weeks=2), "reserves": 3000000, "treasury": 800000})
        after = NOW + timedelta(weeks=2)
        self.assertEqual(list(reserve_check(lead, [two], after)), [])
        self.assertEqual(list(reserve_check(lead, [one, two], NOW)), [])
        checks = list(reserve_check(lead, [two, one], after))
        self.assertEqual([r.outcome for r in checks], ["support", "challenge"])
        self.assertIn("连续两周回落", checks[-1].text)

    def test_funding_verdict_uses_original_threshold(self):
        high = study_for([11, 13, 13])
        lead = funding_lead(high)
        after = study_for([11, 13, 13, 2, 4], DAY + timedelta(days=4))
        self.assertEqual(list(funding_check(lead, after, NOW)), [])
        rows = list(funding_check(lead, after, NOW + timedelta(days=5)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].outcome, "challenge")

    def test_cross_border_only_next_month(self):
        def fact(name, value):
            return PublicFact(label="美国长期证券合计 · " + name, value=value, date=END.replace(month=10, day=1),
                              unit="百万美元", url=None, source="treasury_tic", basis="test")
        lead = capital("flows", Packet(focus="flows", subject="美国跨境证券资金", demo=False,
                       facts=[fact("境外净买入", -36000), fact("近三月境外净买入", 80000)]))
        row = SecurityFlow(name="美国长期证券合计", holdings=100000, netPurchases=600, valuationChange=-11000)
        month = TicMonth(month=END.replace(month=12, day=1), categories=[row])
        batch = PublicBatch(fingerprint="a", facts=[], flows=[month])
        self.assertEqual(list(capital_check(lead, batch, NOW)), [])
        batch.flows[0].month = END.replace(month=11, day=1)
        self.assertEqual(list(capital_check(lead, batch, NOW))[0].outcome, "challenge")

    def test_curve_partial_reversal(self):
        first = END - timedelta(days=9)
        def fact(label, value, start=None):
            return PublicFact(label=label, date=first, start=start, value=value, source="treasury", basis="test",
                              unit="bp" if start else "%", url=None)
        packet = Packet(focus="curve", subject="美国国债", demo=False,
                        facts=[fact("10 年期收益率变动", 20, first - timedelta(days=7)), fact("美国10 年期国债收益率", 4.8)])
        lead = rates(packet)
        history = [TreasuryDay(sessionDate=first+timedelta(days=i), twoYearPct=4.6, tenYearPct=4.68 if i else 4.8)
                   for i in (0, 1, 2, 3, 4, 7)]
        self.assertEqual(list(curve_check(lead, history[:-1], NOW)), [])
        self.assertEqual(list(curve_check(lead, history, NOW))[0].outcome, "challenge")


    def test_issuer_requires_next_gaap_disclosure_and_matching_prior(self):
        def quarter(end, sales, margin, cash, *, basis="GAAP 单季"):
            return [PublicFact(label=label, value=value, date=end, filed=end + timedelta(days=22),
                               source="micron_ir", url=None, unit="%" if label == "净利率" else "百万美元",
                               start=end-timedelta(days=90), basis=basis)
                    for label, value in (("营业收入", sales), ("净利润", sales*margin/100),
                                         ("净利率", margin), ("经营现金流", cash))]
        q = END.replace(month=6, day=30)
        first = quarter(q, 140, 20, 30) + quarter(q.replace(year=q.year-1), 100, 14, 17)
        lead = earnings("MU", Packet(subject="XNAS:MU", focus="quality", facts=first, demo=False), NOW)
        self.assertEqual(lead.direction, "opportunity")
        next_q = q.replace(month=9)
        same = quarter(next_q.replace(year=q.year-1), 110, 19, 24)
        batch = PublicBatch(fingerprint="test", facts=same + quarter(next_q, 150, 14, 12, basis="非 GAAP 单季"))
        self.assertEqual(list(issuer_check(lead, batch, NOW)), [])
        batch.facts = same + quarter(next_q, 150, 14, 12)
        self.assertEqual(list(issuer_check(lead, batch, NOW.replace(month=10, day=19))), [])
        result = list(issuer_check(lead, batch, NOW))
        self.assertEqual(result[0].outcome, "challenge")
        self.assertEqual(result[0].through.date(), next_q + timedelta(days=22))
        self.assertNotIn("自由现金流占净利润", result[0].text)

    def test_etf_compares_annualized_quarter_pace(self):
        day = END.replace(month=6, day=30)
        def flow(end, value):
            return PublicFact(label="ETF 份额净发行", value=value, date=end, filed=end+timedelta(days=70),
                              source="fed", url=None, unit="十亿美元", basis="季调年率")
        packet = Packet(focus="etf", subject="ETF", facts=[flow(day, 450), flow(day.replace(month=3, day=31), 80)], demo=False)
        lead = capital("etf", packet)
        point = EtfQuarter(end=day.replace(month=9), issued=600, bonds=0, treasuries=0, municipals=0,
                           corporates=0, equities=0, moneyFunds=0, other=0)
        self.assertEqual(list(etf_check(lead, [point], NOW.replace(month=8))), [])
        self.assertEqual(list(etf_check(lead, [point], NOW))[0].outcome, "support")
        point.issued = 380
        self.assertEqual(list(etf_check(lead, [point], NOW))[0].outcome, "challenge")

    def test_futures_follow_the_specific_contract_with_highest_normalized_move(self):
        day = END.replace(month=12, day=14)
        def rows(name, code, change, oi):
            return [PublicFact(label=name+" · "+label, value=value, date=day, source="cftc:"+code,
                               url=None, unit="张", basis="期货")
                    for label, value in (("杠杆资金净持仓变化", change), ("未平仓量", oi), ("杠杆资金净持仓", 70))]
        packet = Packet(focus="positions", subject="期货", demo=False,
                        facts=rows("比特币", "A", 40, 1000) + rows("标普 500 E-mini", "B", -30, 500))
        lead = capital("positions", packet)
        def series_for(code):
            return FuturesSeries(contractCode=code, name=code, observations=[
                PositionPoint(date=day + timedelta(days=2), openInterest=400, managers=0, leveraged=55)])
        batch = PublicBatch(fingerprint="test", facts=[], positions=[series_for("A")])
        self.assertEqual(list(capital_check(lead, batch, NOW)), [])
        batch.positions.append(series_for("B"))
        self.assertEqual(list(capital_check(lead, batch, NOW))[0].outcome, "support")
        batch.positions[-1].observations[0].date = day + timedelta(days=3)
        self.assertEqual(list(capital_check(lead, batch, NOW)), [])
