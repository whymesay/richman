from datetime import UTC, date, datetime, timedelta
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

import httpx

from backend import research_chip_market as market
from backend.market import equity_calendar
from backend.research_agent import Investigation, snapshot
from backend.research_grid import HOUR, load_signal
from backend.research_public import FeedBatch
from backend.research_radar import _merge
from backend.research_radar_feeds import _refresh_document, read_document
from backend.research_radar_followup import record_followups, followups
from backend.research_radar_signals import electricity
from backend.research_radar_store import acquire, count, release
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import series

END = datetime(2026, 12, 18, 23, tzinfo=UTC)
START = datetime(2026, 12, 10, 22, tzinfo=UTC)


def report(symbol):
    sessions = equity_calendar(2026)
    days = sessions.sessions_in_range("2026-09-01", "2026-12-18")
    return {"chart": {"error": None, "result": [{
        "meta": {"symbol": "^" + symbol, "currency": "USD", "instrumentType": "INDEX",
                 "exchangeTimezoneName": "America/New_York", "range": "6mo", "dataGranularity": "1d"},
        "timestamp": [int(sessions.session_open(day).timestamp()) for day in days],
        "indicators": {"quote": [{"close": [1000 + i * (3 if symbol == "SOX" else 1) for i in range(len(days))]}]},
    }]}}


class MarketTest(TestCase):
    def setUp(self):
        self.prefix = os.getenv("RICHMAN_TEST_CHIP_PAIR")
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.lead = electricity(load_signal(series(end=START), START))
        self.token = None
        self.calls = []
        self.raw = {market.URL.format(k): json.dumps(report(k)).encode() for k in ("SOX", "NDX")}

    def lease(self, now=END):
        if self.token is None:
            self.token = acquire(self.store, now)
            self.assertIsNotNone(self.token)
            self.addCleanup(release, self.store, now, self.token)
        return self.token

    def sync(self, now=END):
        def provider(req):
            self.calls.append(str(req.url))
            return httpx.Response(200, content=self.raw[str(req.url)])
        return _refresh_document(self.store, "chips", now, self.lease(now), None, 0, lambda: now,
                                 transport=httpx.MockTransport(provider))

    def test_after_and_before_exact_close_holiday_and_publication_delay(self):
        early = datetime(2026, 11, 27, 18, tzinfo=UTC)
        self.assertEqual(market.anchor(early - timedelta(seconds=1)), early.date())
        self.assertEqual(market.anchor(early), date(2026, 11, 30))
        self.assertEqual(market.last_session(early + HOUR), date(2026, 11, 25))
        self.assertEqual(market.last_session(early + market.DELAY), early.date())
        self.assertEqual(market.next_due(END), datetime(2026, 12, 21, 22, 30, tzinfo=UTC))
        self.assertEqual(market.shift(market.anchor(END), 5), date(2026, 12, 29))

    def test_no_opening_partial_wrong_symbol_or_internal_gaps(self):
        for field, value in (("symbol", "^ABC"), ("currency", "HKD"), ("dataGranularity", "1wk")):
            raw = report("SOX")
            raw["chart"]["result"][0]["meta"][field] = value
            with self.assertRaises(ValueError):
                market.parse_index(json.dumps(raw), "SOX", END)
        a, b = [market.parse_index(self.raw[market.URL.format(k)], k, END) for k in ("SOX", "NDX")]
        del a[date(2026, 12, 14)]
        with self.assertRaises(ValueError):
            market.pair(a, b)
        del b[date(2026, 12, 14)]
        with self.assertRaises(ValueError):
            market.pair(a, b)
        raw = report("SOX")
        raw["chart"]["result"][0]["indicators"]["quote"][0]["close"][-1] = None
        self.assertEqual(max(market.parse_index(json.dumps(raw), "SOX", END - HOUR)), date(2026, 12, 17))
        with self.assertRaises(ValueError):
            market.parse_index(json.dumps(raw), "SOX", END)

    def test_budget_and_failure_release_the_hold(self):
        with patch.dict(os.environ, {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}):
            self.assertEqual(self.sync(), "limited")
            self.assertFalse(self.calls)
        self.raw[market.SOX_URL] = b"{}"
        self.assertEqual(self.sync(), "failed")
        self.assertEqual(self.calls, [market.SOX_URL])
        with self.store.connect() as db:
            self.assertIsNone(read_document(db, "chips", END))
            self.assertFalse(db.execute("SELECT 1 FROM public_request_hold").fetchone())

    def history_fixture(self):
        rows = [market.IndexPair(day=market.shift(END.date(), i - 126), sox=1100 + i * 2, ndx=2000 + i)
                for i in range(127)]
        return market.Tape(rows=rows), {r.day: round(3 + i / 100, 2) for i, r in enumerate(rows)}

    def test_history_lags_one_close_and_excludes_missing_interior_and_current_window(self):
        from backend.research_rate_history import RateHistory, build
        tape, levels = self.history_fixture()
        first = build(tape, levels, END)
        self.assertEqual(len(first.windows), 11)
        self.assertEqual(first.windows[0].exit.day, tape.rows[-6].day)
        self.assertEqual(first.windows[0].signal, tape.rows[-12].day)
        self.assertEqual(first.windows[0].entry.day, tape.rows[-11].day)
        self.assertEqual(first.windows[0].start, first.windows[1].exit.day)
        self.assertEqual(first.windows[0].changeBp, 5)
        self.assertEqual(first.facts()[0].value, 11)
        tape.rows[-1].sox *= 3
        self.assertEqual(first, build(tape, levels, END))
        levels.pop(tape.rows[-14].day)
        second = build(tape, levels, END)
        self.assertIsNone(second.windows[0].move)
        self.assertIsNone(second.windows[0].changeBp)
        self.assertEqual(second.facts()[0].value, 10)
        self.assertEqual(first.windows[1:], second.windows[1:])
        self.assertIsNone(build(tape, levels, END + timedelta(days=4)))
        for edit in (lambda r: r["windows"][1].update(changeBp=10),
                     lambda r: r["windows"][1]["entry"].update(sox=42),
                     lambda r: r["windows"][1]["move"].update(relativePp=99),
                     lambda r: r["windows"].pop(1)):
            raw = second.model_dump()
            edit(raw)
            with self.assertRaises(ValueError):
                RateHistory.model_validate(raw)

    def test_history_small_groups_and_flat_rates_are_not_probabilities(self):
        from backend.research_rate_history import build
        tape, levels = self.history_fixture()
        sample = build(tape, levels, END)
        for r in sample.windows[:2]:
            levels[r.start] += 1
        self.assertEqual(len(build(tape, levels, END).facts()), 5)
        levels[sample.windows[2].start] += 1
        self.assertEqual(len(build(tape, levels, END).facts()), 10)
        for r in sample.windows[5:]:
            levels[r.start] = levels[r.signal]
        self.assertEqual(build(tape, levels, END).facts(), [])
        self.assertIsNone(build(tape, {}, END))

    def test_history_readonly_tool_requires_separate_watch_and_auditable_sample(self):
        from backend.research_agent_models import AgentTrace
        from backend.research_rate_history import TOPIC, build
        tape, levels = self.history_fixture()
        sample = build(tape, levels, END)
        catalog = {"chipTape": market.packet_for(tape, END)}
        agent = Investigation(self.store, self.lease(), lambda: END, self.lead.packet, catalog, historical=sample)
        self.assertNotIn(TOPIC, catalog)
        self.assertIn(TOPIC, agent.prompt)
        for action, topic in [("precedents", "chipTape"), ("web_fetch", TOPIC), ("evidence", TOPIC)]:
            self.assertEqual(agent.exchange(action, topic)["status"], "not_available")
        agent.exchange("evidence", "chipTape")
        result = agent.exchange("precedents", TOPIC)
        self.assertEqual(result["watchable"], [])
        self.assertEqual(len(result["facts"]), 5)
        self.assertNotIn("windows", json.dumps(result))
        self.assertEqual(agent.exchange("precedents", TOPIC)["status"], "not_available")
        trace = AgentTrace(steps=agent.steps, evidence=agent.rows, turns=4, previousId=None, priorDate=None,
                           watchRef="X1", trigger="change", verdict="unresolved",
                           comparison={"text": "仅核对历史样本", "refs": ["E1", "X1", "X4", "X5"]})
        self.assertEqual(AgentTrace.model_validate_json(trace.model_dump_json()), trace)
        for edit in (lambda r: r.update(watchRef="X4"),
                     lambda r: r["comparison"]["refs"].remove("X4"),
                     lambda r: r["steps"][1].pop("rateHistory"),
                     lambda r: r["steps"][1].update(tool="evidence"),
                     lambda r: r["evidence"][3]["fact"].update(value=20)):
            raw = trace.model_dump()
            edit(raw)
            with self.assertRaises(ValueError):
                AgentTrace.model_validate(raw)

    def test_response_is_pinned_and_cited_separately(self):
        with self.store.connect() as db:
            self.assertFalse(market.needed(db, END))
            _merge(db, [self.lead], {}, START)
            self.assertTrue(market.needed(db, END))
        self.assertEqual(self.sync(), "ok")
        with self.store.connect() as db:
            db.execute("BEGIN")
            self.assertEqual(count(db, END, "data"), 2)
            doc = read_document(db, "chips", END)
            batch = FeedBatch(self.store, db, END)
            record_followups(db, batch, END)
            study = market.review(db, self.lead, START, END)
            self.assertEqual(study.baseDate, date(2026, 12, 11))
            self.assertGreater(study.fifth.relativePp, 0)
            self.assertEqual(study.first.end, date(2026, 12, 14))
            self.assertFalse(market.needed(db, END))
            self.assertEqual({c.kind for c in followups(db, self.lead.key())}, {"chips1", "chips5"})
            packet = snapshot(self.store, batch, "chipTape", END)
            self.assertEqual(len(packet.facts), 30)
            self.assertIsNone(market.packet_for(doc.tape, END + 3 * timedelta(days=1)))
            doc.tape.rows[-1].sox -= 75
            revised = market.review(db, self.lead, START, END, tape=doc.tape)
            self.assertTrue(revised.revised)
            self.assertEqual(revised.fifth, study.fifth)
        study = Investigation(self.store, self.token, lambda: END, self.lead.packet, {"chipTape": packet})
        result = study.exchange("evidence", "chipTape")
        self.assertEqual(result["watchable"], ["X1", "X2"])
        self.assertEqual(len(result["facts"]), 3)
        self.assertEqual(len(study.exchange("trajectory", "X1")["facts"]), 10)

    @skipUnless(os.getenv("RICHMAN_TEST_CHIP_PAIR"), "optional index samples")
    def test_vendor_sample(self):
        prefix = self.prefix
        self.raw = {market.URL.format(k): Path(prefix + k.lower() + "-yf52.json").read_bytes() for k in ("SOX", "NDX")}
        # Each saved six-month window ends on its own trading day. Replay after
        # publication, checking both series against the independent quote metadata.
        days = {datetime.fromtimestamp(json.loads(body)["chart"]["result"][0]["meta"]["regularMarketTime"],
                                       market.NEW_YORK).date() for body in self.raw.values()}
        self.assertEqual(len(days), 1)
        day = days.pop()
        published = market.close(day) + market.DELAY
        self.assertEqual(self.sync(published), "ok")
        with self.store.connect() as db:
            tape = read_document(db, "chips", published).tape
            self.assertEqual(tape.rows[-1].day, day)
            self.assertGreater(len(tape.rows), 100)


    def test_disjoint_windows_short_reversal_and_frozen_dates(self):
        from backend.research_chip_signal import signal
        from backend.research_claude import MAX_PACKET_BYTES, ClaudeReading, ClaudeError, _validate_citations
        from backend.research_radar_tracking import tracking

        days = equity_calendar(2026).sessions_in_range("2026-06-16", END.date())[-106:]
        self.assertEqual(len(days), 106)
        for direction in (1, -1):
            rows = [market.IndexPair(day=d.date(), sox=100, ndx=100) for d in days]
            tape = market.Tape(rows=rows)
            rows[-1].sox = 100 + direction * 5
            self.assertIsNone(signal(tape, END))
            rows[-2].sox = 100 + direction * 8
            lead = signal(tape, END)
            self.assertEqual(lead.category, "market")
            self.assertIsNone(signal(tape, market.next_due(END)))
            self.assertIsNone(lead.packet.evidence_issue(END))
            self.assertTrue(lead.packet.evidence_issue(END - HOUR))
            self.assertLess(len(lead.packet.prompt().encode()), MAX_PACKET_BYTES)
            self.assertEqual(lead.packet.facts[9].value, 20 if direction == 1 else 0)
            for index in (0, 2, 5, 9, 30):
                corrupt = lead.packet.model_copy(deep=True)
                corrupt.facts[index].value += 1
                self.assertTrue(corrupt.evidence_issue(END))
            claim = dict(text="只比较价格变化。", refs=["E1", "E2", "E3", "E6", "E10"])
            answer = ClaudeReading(observation=claim, nextCheck=claim, counterpoint=claim)
            _validate_citations(answer, lead.packet)
            answer.observation.refs.pop()
            with self.assertRaises(ClaudeError):
                _validate_citations(answer, lead.packet)
        with self.store.connect() as db:
            _merge(db, [lead], {}, END)
            track, = tracking(db, END).items
            self.assertEqual({s.kind: s.targetAt.date() for s in track.steps},
                             {"chipRates5": date(2026, 12, 28), "chips1": date(2026, 12, 22), "chips5": date(2026, 12, 29)})
            self.assertEqual(market.shift(date(2026, 1, 2), -105).year, 2025)


    def test_registered_strength_compares_absolute_and_relative_returns_before_fifth_session(self):
        from backend.research_strength import StrengthPlan, outcome
        from types import SimpleNamespace
        base = market.IndexPair(day=END.date(), sox=100, ndx=100)
        due = market.shift(END.date(), 2)
        at = market.close(due) + market.DELAY
        plan = StrengthPlan(reportId="a" * 32, registeredAt=END, baseline=base, real=2.84,
                            due=due, final=market.shift(END.date(), 5))
        row = market.IndexPair(day=due, sox=102, ndx=101)
        tape = SimpleNamespace(rows=[base.model_copy(), row])
        levels = {END.date(): 2.84, due: 2.87}
        self.assertIsNone(outcome(plan, tape, levels, at - HOUR))
        self.assertIsNone(outcome(plan, tape, {due: 2.87}, at))
        self.assertIsNone(outcome(plan, tape, {END.date(): 2.84}, at))
        self.assertEqual(outcome(plan, tape, levels, at).state, "strength")
        self.assertEqual(outcome(plan, tape, levels, at).realBp, 3)
        row.sox, row.ndx = 99, 98
        self.assertEqual(outcome(plan, tape, levels, at).state, "relative")
        row.sox = 97
        self.assertEqual(outcome(plan, tape, levels, at).state, "weakness")
        levels[due] = 2.81
        self.assertEqual(outcome(plan, tape, levels, at).state, "unconfirmed")
        tape.rows[0].sox += 1
        self.assertIsNone(outcome(plan, tape, levels, at))

    def test_rate_followup_uses_observation_date_not_detection_and_rejects_missing_day(self):
        from backend.research_chip_rates import follow, read
        from backend.research_chip_signal import signal
        from backend.research_public import PublicBatch, RealYieldDay
        from backend.research_rates import TreasuryDay

        cal = equity_calendar(END.year)
        days = [d.date() for d in cal.sessions_in_range("2026-06-16", date(2026, 12, 29))]
        prices = [market.IndexPair(day=d, sox=100, ndx=100) for d in days]
        rows = [p for p in prices if p.day <= END.date()]
        rows[-1].sox, rows[-2].sox = 105, 108
        source = market.Tape(rows=rows)
        lead = signal(source, END)
        now = END + HOUR * 10
        levels = {date(2026, 12, 11): 2.79, date(2026, 12, 17): 2.86, END.date(): 2.84}

        def install(db, at):
            nominal = [TreasuryDay(sessionDate=d, twoYearPct=4, tenYearPct=5) for d in levels]
            real = [RealYieldDay(sessionDate=d, realPct=r) for d, r in levels.items()]
            for key, items in [("tips", real), ("treasury", nominal)]:
                doc = PublicBatch(facts=[], fingerprint=key, rates=items if key == "treasury" else None,
                                  tips=items if key == "tips" else None)
                db.execute("INSERT OR REPLACE INTO public_research_feed VALUES (?,?,?, 'ok',?,?)",
                           (key, at.isoformat(), at.isoformat(), at.isoformat(), doc.model_dump_json()))
            return FeedBatch(self.store, db, at)

        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(list(follow(db, install(db, now), lead, now, source, now)), [])
            basis = read(db, lead, now, now)
            self.assertEqual((basis.weekBp, basis.dayBp), (5, -2))
            from backend.research_chip_rates import packet_for
            rates = packet_for(basis)
            self.assertEqual([(f.start, f.value) for f in rates.facts],
                             [(date(2026, 12, 17), -2), (date(2026, 12, 11), 5)])
            self.assertEqual(basis.due, date(2026, 12, 28))
            levels[END.date()] = 3.1
            levels[date(2026, 12, 29)] = 3.2
            later = datetime(2026, 12, 29, 23, tzinfo=UTC)
            future = market.Tape(rows=prices)
            self.assertEqual(list(follow(db, install(db, later), lead, now, future, later)), [])
            levels[basis.due] = 2.90
            price = next(row for row in future.rows if row.day == basis.due)
            price.sox = 111
            result, = follow(db, install(db, later), lead, now, future, later)
            self.assertEqual(result.through, market.close(basis.due))
            self.assertIn("+6 bp", result.text)
            self.assertIn("反驳", result.text)
            self.assertEqual(read(db, lead, now, later), basis)
