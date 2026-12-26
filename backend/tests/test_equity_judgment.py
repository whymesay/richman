"""End-to-end tests use fabricated prices, documents and injected clocks only."""

from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app import create_app
from backend.company_financials import (
    CATALOG_CIKS,
    Filing,
    append_sec,
    manual_identity,
    sec_identity,
)
from backend.demo import DEMO_LAST_CLOSE, DemoUsEquityProvider
from backend.equity_composite import (
    CompositeCall,
    _valuation,
    consensus,
    scenarios,
    timeline,
    vote,
)
from backend.equity_forward import FrozenCall, evaluate
from backend.equity_fundamentals import financial_points
from backend.equity_history import (
    FIRST_EVALUATION,
    RECENT,
    EquityHistory,
    HistoryBar,
    download,
    read_csv,
    save_history,
    sessions,
)
from backend.equity_studies import StudyIndex, studies, study_scope
from backend.equity_validation import Outcome, hit, pool, rate, summarize, validate
from backend.market import US_EQUITY_INSTRUMENTS
from backend.research_analysis import BENCHMARK_ID
from backend.research_public import _QuotaReached
from backend.research_sources import ResearchSources
from backend.research_store import ResearchStore
from backend.tests.test_company_rolling import apple
from backend.tests.test_company_sec_cash import CIK, TAGS, parse, statements

NOW = DEMO_LAST_CLOSE + timedelta(hours=1)
KEY = "XNAS:AAPL"
MARKET = BENCHMARK_ID
ITEMS = {i.id: i for i in US_EQUITY_INSTRUMENTS}
ROOT = "/api/v1/research/companies"
STUDY = ROOT + "/XNAS%3AAAPL/judgment"
ACTION = {"X-Richman-Action": "research"}


def bar(day, price, split=0):
    return HistoryBar(sessionDate=day, open=price, high=price + 1, low=price - 1, close=price, volume=1000, split=split)


def prices(key=KEY, now=NOW, start=2020):
    days = [d for d in sessions(now.year) if d.year >= start and d <= now.date()]
    return EquityHistory(instrumentId=key, source="yfinance", fetchedAt=now, bars=[
        bar(d, 100 if key == MARKET else 100 + i / 20) for i, d in enumerate(days)
    ])


def filings():
    return [Filing(
        source="sec", observed=NOW, reference=f"10-K · {filed}", url=f"https://www.sec.gov/{filed}",
        start=date(y - 1, 10, 1), end=date(y, 9, 30), filed=date(filed, 10, 5), period="annual",
        revenue=100 + (y - 2020) * 4, operating=20 + (y - 2020) * 3, eps=2 ** (y - 2020),
    ) for filed in range(2020, 2027) for y in (filed, filed - 1)]


def seed(store):
    with store.connect() as db:
        for key in (KEY, MARKET):
            save_history(db, prices(key))
        db.execute("INSERT INTO company_sync VALUES(?,?,?,NULL)", (KEY, CIK, NOW.isoformat()))
    append_sec(store, KEY, CIK, NOW, filings())


class DisclosureTest(TestCase):
    def test_catalog_is_manual_only_and_never_expands_an_explicit_map(self):
        contact = {"RICHMAN_SEC_USER_AGENT": "Research test@example.org"}
        sources = ResearchSources.from_settings(config=contact, filing_order=("sec_edgar",))
        self.assertIsNone(sec_identity(sources, "XNAS:AMZN"))
        self.assertEqual(manual_identity(sources, "XNAS:AMZN"), "0001018724")
        self.assertIsNone(manual_identity(sources, "XNYS:AMZN"))
        self.assertIsNone(manual_identity(sources, MARKET))
        self.assertTrue(all(ITEMS[key].id == key for key in CATALOG_CIKS))
        disabled = ResearchSources.from_settings(config={}, filing_order=("sec_edgar",))
        self.assertIsNone(manual_identity(disabled, KEY))
        other = ResearchSources.from_settings(
            config={**contact, "RICHMAN_SEC_CIKS": '{"XNAS:MSFT": 789019}'}, filing_order=("sec_edgar",))
        self.assertIsNone(manual_identity(other, KEY))
        self.assertEqual(manual_identity(other, "XNAS:MSFT"), "0000789019")

    def test_assumptions_agree_with_full_replay_and_leave_the_record_untouched(self):
        stock, spy, rows = prices(), prices(MARKET), filings()
        initial = timeline(stock, spy, rows)
        today = replace(initial.calls[stock.through])
        matrix = scenarios(initial)
        self.assertEqual(len(matrix), 25)
        self.assertEqual(matrix[12].direction, today.direction)
        self.assertNotEqual(matrix[0].direction, today.direction)
        for item in matrix:
            last = bar(stock.through, item.price)
            hypothetical = stock.model_copy(update={"bars": [*stock.bars[:-1], last]})
            # The new EPS is available only at this close, so no prior
            # percentile observation or filing can change.
            override = rows[-2].model_copy(update={"eps": item.eps, "observed": NOW - timedelta(days=1)})
            changed = timeline(hypothetical, spy, [*rows, override]).calls[stock.through]
            for field in ("trend", "strength", "valuation", "pe", "peRankPct", "direction"):
                self.assertEqual(getattr(item, field), getattr(changed, field))
        self.assertEqual(today, initial.calls[stock.through])
        self.assertEqual(scenarios(timeline(stock, None, rows)), [])

    def test_year_to_date_eps_is_bound_to_its_column_and_accession(self):
        facts = statements()
        eps = [{**row, "val": value} for row, value in zip(facts[TAGS[0]]["units"]["USD"],
                                                          (1, 2, 3.75, 4.25, 1.75, 1.5), strict=True)]
        facts["EarningsPerShareDiluted"] = {"units": {"USD/shares": eps}}
        def current():
            return max(parse(facts), key=lambda r: r.end)

        self.assertEqual((current().eps, current().cumulativeEps), (1.75, 3.75))
        eps.append({**eps[2], "val": 9, "accn": "0000320193-25-000100"})
        self.assertEqual(current().cumulativeEps, 3.75)
        # A future amendment cannot erase the original reported column.
        facts[TAGS[1]]["units"]["USD"].append({
            **eps[-1], "form": "10-Q/A", "filed": "2025-05-05", "val": 2000,
        })
        self.assertIsNone(current().secCash)
        self.assertEqual((current().secYtd.revenue, current().cumulativeEps), (219659, 3.75))
        eps.append({**eps[2], "val": 9})
        self.assertIsNone(current().cumulativeEps)
        self.assertEqual(current().eps, 1.75)

    def test_ttm_uses_comparative_doc_split_basis_and_never_standalone_q2(self):
        series = prices()
        rows = apple()
        for r in rows:
            r.eps = 12 if r.period == "annual" else 77
            if r.secCash:
                r.cumulativeEps = 5 if r.end.year == 2025 else 4
        next(b for b in series.bars if b.sessionDate == date(2025, 1, 10)).split = 2
        point = financial_points(rows, series)[-1]
        self.assertEqual(point.eps, 12 / 2 + 5 - 4)
        self.assertEqual([x.splitDivisor for x in point.terms], [2, 1, 1])
        self.assertEqual(point.operatingChange, 9124)
        next(r for r in rows if r.end == point.end).cumulativeEps = None
        self.assertIsNone(financial_points(rows, series)[-1].eps)
        next(b for b in series.bars if b.sessionDate == date(2024, 10, 10)).split = 2
        self.assertIsNone(financial_points(rows, series)[-1].terms[0].splitDivisor)

    def test_amendment_cannot_leak_into_current_or_preceding_close(self):
        tape, spy, rows = prices(), prices(MARKET), filings()
        current = rows[-2]
        revised = current.model_copy(update={"eps": -2, "observed": datetime(2026, 11, 19, 2, tzinfo=UTC)})
        before = timeline(tape, spy, rows)
        after = timeline(tape, spy, [*rows, revised])
        self.assertEqual(after.calls[current.filed].issue, "oldFiling")
        self.assertEqual(after.calls[date(2026, 10, 6)].financialDate, current.filed)
        # UTC Nov 19 02:00 is still Nov 18 in New York.
        day = date(2026, 11, 18)
        self.assertTrue(all(before.calls[d] == after.calls[d] for d in before.calls if d <= day))
        self.assertEqual(after.calls[date(2026, 11, 19)].issue, "nonPositive")
        self.assertEqual(before.calls[tape.through].direction, "bullish")
        self.assertIsNone(after.calls[tape.through].direction)
        self.assertTrue(all(p.available < tape.through for p in after.filings.values()))

    def test_no_cross_source_or_undated_fundamental_votes(self):
        tape = prices()
        for edit in ({"source": "manual"}, {"source": "yahoo"}, {"source": "demo"},
                     {"source": "issuer"}, {"filedKnown": False}, {"start": None}, {"url": None}):
            self.assertEqual(financial_points([r.model_copy(update=edit) for r in filings()], tape), [])
        self.assertIsNone(financial_points(filings()[:-1], tape)[-1].eps)

    def test_ties_boundaries_and_valuation_history_exclude_today(self):
        self.assertEqual(vote(-2 - 1e-14, 2), "neutral")
        self.assertEqual(vote(2 + 1e-8, 2), "bullish")
        self.assertEqual(consensus("bullish", "neutral", "neutral", "bullish"), "bullish")
        self.assertEqual(consensus("neutral", "bearish", "bearish", "neutral"), "bearish")
        self.assertEqual(consensus("bullish", "bullish", "bullish", "bearish"), "neutral")
        self.assertEqual(consensus("bullish", "bearish", "bullish", "bullish"), "neutral")
        point = financial_points(filings(), prices())[-1]
        call = CompositeCall(sessionDate=NOW.date(), close=2 * point.eps)
        self.assertEqual(_valuation(call, point.model_copy(update={"eps": 1e-310}), [1] * 252), "earnings")
        self.assertIsNone(call.pe)
        self.assertEqual(_valuation(call, point, [2] * 251), "peHistory")
        for n in (84, 168):
            self.assertIsNone(_valuation(call, point, [1] * n + [3] * (252 - n)))
            self.assertEqual(call.valuation, "neutral")
        self.assertIsNone(_valuation(call, point, [2] * 252))
        self.assertEqual(call.peRankPct, 50)
        line = timeline(prices(), prices(MARKET), filings())
        day = line.calendar[-1]
        hist = [line.calls[d].pe for d in line.calendar[-757:-1] if line.calls[d].pe is not None]
        self.assertEqual(line.calls[day].peDays, len(hist))
        self.assertAlmostEqual(line.calls[day].peRankPct, sum(v < line.calls[day].pe for v in hist) * 100 / len(hist))


class AccuracyTest(TestCase):
    def test_fixed_calendar_parity_no_overlap_no_same_close_or_incomplete_hold(self):
        line = timeline(prices(start=2012), prices(MARKET, start=2012), filings())
        dates = line.calendar
        start = dates.index(FIRST_EVALUATION)
        for day in dates[start:]:
            line.calls[day].issue = None
            line.calls[day].direction = "bullish"
        # Force a gap between the signal close and the actual next open.
        line.stock[dates[start + 1]].open = line.stock[dates[start + 1]].high
        for h in (5, 20, 60):
            with self.subTest(h=h):
                report = validate(line, h)
                signals = list(range(start, len(dates) - h, h))
                self.assertEqual(report.full.accuracy.count, len(signals))
                self.assertEqual(report.full.offsets, h)
                self.assertEqual(report.full.offsetsAhead, 0)
                self.assertEqual(report.full.minLeadPp, 0)
                self.assertEqual(report.full.accuracy, report.full.alwaysUp)
                self.assertEqual(report.full.scheduled, report.early.scheduled + report.recent.scheduled + report.crossing)
                self.assertLess(report.early.lastDate, RECENT)
                self.assertGreaterEqual(report.recent.firstDate, RECENT)
                for r, i in zip(reversed(report.samples), signals, strict=True):
                    self.assertEqual((r.call.sessionDate, r.entryDate, r.endDate), (dates[i], dates[i+1], dates[i+h]))
                    self.assertEqual(r.entryOpen, line.stock[dates[i+1]].open)
                    self.assertAlmostEqual(r.returnPct, (r.endClose / r.entryOpen - 1) * 100)
                    self.assertEqual(r.correct, r.endClose > r.entryOpen)
                    self.assertLessEqual(r.lowPct, r.returnPct)
                    self.assertGreaterEqual(r.highPct, r.returnPct)
                    self.assertEqual(r.spyReturnPct, 0)
        self.assertFalse(validate(line, 5).samples[-1].correct)
        with self.assertRaisesRegex(ValueError, "equity_horizon"):
            validate(line, 7)

    def test_missing_bar_skips_whole_hold_and_resets_technical_history(self):
        primary, spy = prices(), prices(MARKET)
        line = timeline(primary, spy, filings())
        initial = validate(line, 5)
        target = initial.samples[0]
        removed = line.calendar[line.calendar.index(target.entryDate) + 1]
        spy.bars = [b for b in spy.bars if b.sessionDate != removed]
        gap = timeline(primary, spy, filings())
        report = validate(gap, 5)
        self.assertEqual(report.full.skipped["window"], 1)
        self.assertEqual(report.full.scheduled, initial.full.scheduled)
        self.assertEqual(gap.calls[target.endDate].issue, "benchmark")
        self.assertEqual(gap.calls[target.call.sessionDate], target.call)
        primary.bars = [b for b in primary.bars if b.sessionDate != removed]
        self.assertEqual(timeline(primary, spy, filings()).calls[primary.through].issue, "shortHistory")

    def test_confusion_counts_flats_abstentions_and_balanced_accuracy(self):
        def result(sign, move):
            return Outcome(call=CompositeCall(sessionDate=NOW.date(), close=100, direction=sign, trend="bullish"),
                           entryDate=date(2026, 12, 1), endDate=date(2026, 12, 7), entryOpen=100, endClose=100+move,
                           returnPct=move, spyReturnPct=1, lowPct=-9, highPct=9,
                           correct=None if sign == "neutral" else hit(sign, move))
        rows = [result("bullish", 2), result("bullish", 1), result("bullish", -1),
                result("bearish", -2), result("bearish", 0), result("neutral", 1)]
        a = summarize(rows, Counter(prices=2, window=2))
        self.assertEqual((a.scheduled, a.neutral, a.flat, a.coveragePct), (10, 1, 1, 50))
        self.assertEqual((a.accuracy, a.alwaysUp, a.relative), (rate(3, 5), rate(2, 5), rate(3, 5)))
        self.assertEqual((a.upRecall, a.downRecall, a.balancedPct), (rate(2, 2), rate(1, 2), 75))
        self.assertEqual(a.bearish.medianReturnPct, -1)
        self.assertEqual(a.bearish.medianAdversePct, 9)
        self.assertEqual(a.bullish.worstAdversePct, 9)
        self.assertEqual([y.model_dump() for y in a.annual], [
            {"year": 2026, "bullish": 3, "bearish": 2, "hits": 3, "rises": 2},
        ])
        self.assertIsNone(summarize(rows[:2], Counter()).balancedPct)
        self.assertIsNone(rate(0, 0).ratePct)
        self.assertEqual((rate(0, 1).low95Pct, rate(1, 1).high95Pct), (0, 100))
        self.assertAlmostEqual(rate(5, 10).low95Pct, 23.659309, places=5)

    def test_financial_confirmation_keeps_sides_and_same_date_comparisons_separate(self):
        def observation(day, trend, strength, operations, move):
            direction = consensus(trend, strength, operations, "neutral")
            signal = NOW.date() - timedelta(days=day)
            return Outcome(
                call=CompositeCall(sessionDate=signal, close=100, direction=direction, trend=trend,
                                   strength=strength, operations=operations, valuation="neutral"),
                entryDate=signal + timedelta(days=1), endDate=signal + timedelta(days=7),
                entryOpen=100, endClose=100 + move, returnPct=move, spyReturnPct=0, lowPct=-2, highPct=2,
                correct=hit(direction, move) if direction != "neutral" else None,
            )

        up, down, flat = "bullish", "bearish", "neutral"
        samples = [
            observation(10, up, flat, up, 2), observation(10, down, down, down, -1),
            observation(20, down, flat, down, 1), observation(20, down, down, down, -2),
            observation(30, down, down, down, 1), observation(40, up, up, up, -1),
            observation(50, flat, up, down, 2), observation(50, up, up, flat, -1),
            observation(60, down, flat, up, 0), observation(60, down, down, up, -1),
            observation(60, flat, down, flat, 1), observation(60, down, up, down, -1),
        ]
        stats = summarize(samples, Counter(window=1))
        self.assertEqual((stats.signalDays, stats.daysAhead, stats.daysBehind), (4, 1, 1))
        self.assertEqual((stats.bullish.hits, stats.bullish.count), (1, 2))
        self.assertEqual((stats.bearish.hits, stats.bearish.count), (2, 4))
        self.assertEqual(stats.unconfirmedBullish, rate(1, 2))
        self.assertEqual(stats.unconfirmedBearish, rate(1, 3))
        self.assertEqual((stats.neutral, stats.accuracy.count, stats.scheduled), (6, 6, 13))

    def test_pool_offsets_compare_same_days_and_do_not_multiply_observations(self):
        line = timeline(prices(), prices(MARKET), filings())
        first = validate(line)
        for c in line.calls.values():
            if c.direction == "bullish":
                c.direction = "bearish"
        second = validate(line)
        a = pool([first, second], "full")
        self.assertEqual(a.accuracy.count, 2 * first.full.accuracy.count)
        self.assertIsNone(a.accuracy.low95Pct)
        self.assertIsNone(a.bearish.high95Pct)
        self.assertIsNotNone(first.full.accuracy.low95Pct)
        self.assertEqual((a.minOffsetPct, a.maxOffsetPct, a.minLeadPp, a.maxLeadPp), (50, 50, -50, -50))
        self.assertEqual(a.offsetsAhead, 0)
        with self.assertRaisesRegex(ValueError, "equity_inconsistent_windows"):
            pool([first, validate(line, 5)], "full")


class HistoryTest(TestCase):
    def test_replay_clock_is_explicit_and_limited_to_past_read_only_exports(self):
        next_week = NOW + timedelta(days=7)
        replay = NOW.date(), NOW
        self.assertGreater(study_scope(False, next_week, 20, False, [], True).expected, NOW.date())
        page = study_scope(False, next_week, 20, False, [], True, replay)
        self.assertEqual((page.expected, page.checkedAt), replay)
        for demo, locked, clock in ((True, True, next_week), (False, False, next_week), (False, True, NOW - timedelta(days=1))):
            with self.assertRaisesRegex(ValueError, "invalid_equity_replay"):
                study_scope(demo, clock, 20, False, [], locked, replay)

    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.store = ResearchStore(self.directory / "basis.sqlite3")
        self.addCleanup(self.store.close)

    def test_reject_missing_actions_non_session_future_and_duplicate_rows(self):
        b = bar(NOW.date(), 12)
        with self.assertRaises(ValidationError):
            HistoryBar.model_validate(b.model_dump(exclude={"split"}))
        for invalid in [[b, b], [bar(date(2026, 11, 26), 12)], [bar(date(2026, 12, 1), 12)]]:
            with self.assertRaisesRegex(ValueError, "equity_history_date"):
                EquityHistory(instrumentId=KEY, source="yfinance", fetchedAt=NOW, bars=invalid)
        csv = self.directory / "AAPL.csv"
        csv.write_text("Date,Open,Close,Adj Close,High,Low,Volume,Stock Splits\n2026-11-30,6,6,1,7,5,20,2\n")
        actual = read_csv(csv, KEY, NOW).bars[0]
        self.assertEqual((actual.close, actual.split), (6, 2))
        with self.assertRaisesRegex(ValueError, "equity_history_bar"):
            HistoryBar.model_validate({**b.model_dump(), "close": 15})

    def test_vendor_identifies_instrument_before_accepting_entire_series(self):
        import pandas as pd
        data = prices(start=2026)
        frame = pd.DataFrame([[b.open, b.high, b.low, b.close, b.volume, b.split] for b in data.bars],
                             index=pd.DatetimeIndex([b.sessionDate for b in data.bars], tz="America/New_York"),
                             columns=["Open", "High", "Low", "Close", "Volume", "Stock Splits"])
        with patch("yfinance.Ticker") as ticker:
            feed = ticker.return_value
            feed.history_metadata = {"symbol": "AAPL", "currency": "USD", "exchangeTimezoneName": "America/New_York"}
            feed.history.return_value = frame
            self.assertEqual(download(ITEMS[KEY], NOW), data)
            self.assertFalse(feed.history.call_args.kwargs["auto_adjust"])
            self.assertTrue(feed.history.call_args.kwargs["actions"])
            feed.history.return_value = frame.iloc[:-1]
            with self.assertRaisesRegex(ValueError, "equity_history_incomplete"):
                download(ITEMS[KEY], NOW)
            feed.history_metadata["currency"] = "CAD"
            with self.assertRaisesRegex(ValueError, "equity_history_identity"):
                download(ITEMS[KEY], NOW)

    def test_unexpected_removed_session_rejected_and_corruption_recoverable(self):
        seed(self.store)
        tape = prices(now=datetime(2026, 12, 1, 22, tzinfo=UTC))
        tape.bars.pop(400)
        with self.store.connect() as db:
            with self.assertRaisesRegex(ValueError, "equity_history_truncated"):
                save_history(db, tape)
            db.execute("UPDATE company_price_history SET data=x'1234' WHERE instrument=?", (KEY,))
        scope = study_scope(False, NOW, 20, True, [])
        index = StudyIndex()
        unavailable, = index.read(self.store, {KEY: CIK}, scope)
        self.assertIsNone(unavailable.row.current)
        with patch("backend.equity_history.download", return_value=prices()) as upstream:
            cached = index.refresh_prices(self.store, [ITEMS[KEY], ITEMS[MARKET]], NOW, lambda: None)
        self.assertEqual(cached, {KEY: True, MARKET: False})
        self.assertEqual(upstream.call_count, 1)
        fixed, = index.read(self.store, {KEY: CIK}, scope)
        self.assertEqual(fixed.row.current.direction, "bullish")

    def test_stale_benchmark_missing_and_metadata_mismatch_cannot_issue_call(self):
        primary, spy = prices(), prices(MARKET)
        future = studies(KEY, primary, spy, filings(), date(2026, 12, 1), {20: "version"})[20]
        self.assertIsNone(future.row.current.direction)
        self.assertEqual(future.row.current.issue, "stale")
        self.assertGreater(future.validation.full.accuracy.count, 0)
        for other in [None, primary, spy.model_copy(update={"source": "demo"})]:
            self.assertEqual(timeline(primary, other, filings()).calls[NOW.date()].issue, "benchmark")
        with self.assertRaisesRegex(ValueError, "equity_history_identity"):
            studies(MARKET, primary, spy, filings(), NOW.date(), {20: "version"})


class JudgmentApiTest(TestCase):
    def setUp(self):
        self.now = NOW
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3"

    def client(self, mode="live", *, populate=True, read_only=False):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": mode, "RICHMAN_EQUITY_VENDORS": "yfinance",
        }, clear=True))
        if populate:
            store = ResearchStore(self.path)
            seed(store)
            store.close()
        self.store = ResearchStore(self.path, read_only=read_only)
        app = create_app(provider=DemoUsEquityProvider(), research_store=self.store)
        self.engine = app.state.research
        self.engine.now = lambda: self.now
        return self.enterContext(TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2411)))

    def test_demo_never_reads_live_archive_or_requests_vendors_and_requires_same_origin(self):
        client = self.client("demo")
        with patch("backend.equity_history.download", side_effect=AssertionError("unexpected fetch")), \
                patch("backend.company_financials.collect", side_effect=AssertionError("unexpected SEC")):
            book = client.get(ROOT + "/judgments").raise_for_status().json()
            self.assertTrue(book["demo"])
            self.assertFalse(book["canUpdatePrices"])
            calls = {r["instrumentId"]: r["current"]["direction"] for r in book["rows"]}
            self.assertEqual(calls["XNYS:JPM"], "bullish")
            self.assertEqual(calls["XNAS:ALAB"], "bearish")
            self.assertNotIn(MARKET, calls)
            self.assertIsNone(book["accuracy"]["accuracy"]["low95Pct"])
            page = client.get(STUDY).raise_for_status().json()
            self.assertIsNone(page["forward"])
            self.assertIsNone(page["row"]["syncedAt"])
            self.assertIsNone(page["row"]["financials"]["url"])
            self.assertEqual(client.get(STUDY + "?horizon=10").json()["detail"], "equity_horizon")
            self.assertEqual(client.get(ROOT + "/" + MARKET + "/judgment").json()["detail"], "company_not_found")
            body = {"version": page["row"]["version"], "horizon": 20}
            self.assertEqual(client.post(STUDY + "/prices", headers=ACTION).json()["detail"], "equity_history_disabled")
            self.assertEqual(client.post(STUDY + "/forward", headers=ACTION, json=body).json()["detail"],
                             "equity_record_disabled")
            self.assertEqual(client.post(STUDY + "/prices").json()["detail"], "research_local_only")

    def test_read_only_keeps_existing_studies_without_requiring_live_credentials(self):
        client = self.client(read_only=True)
        page = client.get(STUDY).raise_for_status().json()
        self.assertTrue(page["readOnly"])
        self.assertEqual(page["row"]["current"]["direction"], "bullish")
        self.assertEqual(page["forward"]["state"], "readOnly")
        self.assertFalse(page["canUpdatePrices"])
        self.assertFalse(page["secSyncIds"])
        body = {"version": page["row"]["version"], "horizon": 20}
        self.assertEqual(client.post(STUDY + "/forward", json=body, headers=ACTION).status_code, 403)
        self.assertEqual(client.post(STUDY + "/prices", headers=ACTION).status_code, 403)

    def test_brief_full_screen_agree_cache_versions_and_mode_stay_isolated(self):
        client = self.client()
        with patch("backend.equity_studies.timeline", wraps=timeline) as compute:
            brief = client.get(STUDY + "?brief=true").raise_for_status().json()
            self.assertIsNone(brief["validation"])
            self.assertIsNone(brief["forward"])
            self.assertEqual(brief["filings"], {})
            self.assertEqual(brief["scenarios"], [])
            self.assertNotIn("annual", brief["row"]["accuracy"])
            page = client.get(STUDY).raise_for_status().json()
            rows = client.get(ROOT + "/judgments").raise_for_status().json()["rows"]
            self.assertEqual(page["scenarios"][12]["direction"], page["row"]["current"]["direction"])
            self.assertEqual(sum(y["hits"] for y in page["validation"]["full"]["annual"]),
                             page["row"]["accuracy"]["accuracy"]["hits"])
            self.assertEqual(brief["row"], page["row"])
            self.assertEqual(next(s for s in rows if s["instrumentId"] == KEY), page["row"])
            self.assertEqual(compute.call_count, 1)
            for s in page["validation"]["samples"]:
                day = s["call"]["financialDate"]
                self.assertEqual(page["filings"][day]["available"], day)
                self.assertLess(day, s["call"]["sessionDate"])
            changed = client.get(STUDY + "?horizon=5").raise_for_status().json()
            self.assertEqual(changed["row"]["current"], page["row"]["current"])
            self.assertNotEqual(changed["row"]["version"], page["row"]["version"])
            self.assertEqual(compute.call_count, 1)
            with patch("backend.company_financials.sec_identity", return_value="0000000999"):
                other = client.get(STUDY).raise_for_status().json()
            self.assertEqual(other["row"]["current"]["issue"], "filing")
            self.assertIsNone(other["row"]["financials"])
            self.now += timedelta(days=1)
            stale = client.get(STUDY).raise_for_status().json()
            self.assertEqual(stale["row"]["current"]["issue"], "stale")
            self.assertIsNone(stale["row"]["current"]["direction"])

    def test_same_session_cooldown_and_failed_benchmark_is_atomic(self):
        client = self.client(populate=False)
        self.assertIsNone(client.get(STUDY).json()["row"]["current"])
        with patch("backend.equity_history.download", side_effect=[prices(), ValueError("SPY")]):
            self.assertEqual(client.post(STUDY + "/prices", headers=ACTION).json()["detail"],
                             "equity_history_unavailable")
        self.assertIsNone(client.get(STUDY).json()["row"]["current"])
        with patch("backend.research_public._Meter.before_request", side_effect=_QuotaReached):
            self.assertEqual(client.post(STUDY + "/prices", headers=ACTION).json()["detail"], "equity_history_quota")
        with patch("backend.equity_history.download", side_effect=lambda item, now: prices(item.id, now)) as upstream:
            result = client.post(STUDY + "/prices", headers=ACTION).raise_for_status().json()
            self.assertEqual(result, {KEY: True, MARKET: True})
            self.assertEqual(client.post(STUDY + "/prices", headers=ACTION).json(), {KEY: False, MARKET: False})
            self.assertEqual(upstream.call_count, 2)
            self.assertEqual(client.get(STUDY).json()["row"]["current"]["issue"], "filing")
            self.now += timedelta(days=1)
            self.assertEqual(client.post(STUDY + "/prices", headers=ACTION).json(), {KEY: True, MARKET: True})
            self.assertEqual(upstream.call_count, 4)

    def test_no_backfill_appended_disclosure_or_replayed_version(self):
        client = self.client()
        page = client.get(STUDY).raise_for_status().json()
        body = {"version": page["row"]["version"], "horizon": 20}

        def post(**changes):
            return client.post(STUDY + "/forward", headers=ACTION, json={**body, **changes})

        self.assertEqual(post(direction="bullish").status_code, 422)
        self.assertEqual(post(horizon=5).json()["detail"], "equity_study_changed")
        self.assertEqual(post(version="a"*64).json()["detail"], "equity_study_changed")
        original = filings()[-2]
        append_sec(self.store, KEY, CIK, self.now, [original.model_copy(update={"eps": 1})])
        self.assertEqual(post().json()["detail"], "equity_study_changed")
        body["version"] = client.get(STUDY).json()["row"]["version"]
        self.now = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
        self.assertEqual(post().json()["detail"], "equity_record_closed")
        self.assertEqual(client.get(STUDY).json()["forward"]["state"], "closed")
        self.assertEqual(client.get(STUDY).json()["forward"]["entries"], [])

    def test_single_immutable_record_waits_for_five_whole_sessions_and_checks_both_tapes(self):
        client = self.client()
        page = client.get(STUDY).raise_for_status().json()
        self.assertEqual(page["forward"]["state"], "open")
        body = {"version": page["row"]["version"], "horizon": 20}
        result = client.post(STUDY + "/forward", headers=ACTION, json=body).raise_for_status().json()
        self.assertEqual(result["state"], "recorded")
        saved, = result["entries"]
        self.assertEqual(saved["saved"]["call"], page["row"]["current"])
        self.assertEqual(saved["saved"]["financials"], page["row"]["financials"])
        self.assertEqual(saved["status"], "waiting")
        self.assertEqual(client.post(STUDY + "/forward", headers=ACTION, json=body).json()["detail"],
                         "equity_already_recorded")
        short = STUDY + "?horizon=5"
        entry, = client.get(short).json()["forward"]["entries"]
        self.assertEqual((entry["entryDate"], entry["endDate"]), ("2026-12-01", "2026-12-07"))
        self.now = datetime(2026, 12, 7, 21, 19, tzinfo=UTC)
        self.assertEqual(client.get(short).json()["forward"]["entries"][0]["status"], "waiting")
        self.now += timedelta(minutes=2)
        self.assertEqual(client.get(short).json()["forward"]["entries"][0]["status"], "missing")
        stock, spy = prices(KEY, self.now), prices(MARKET, self.now)
        with self.store.connect() as db:
            for tape in (stock, spy):
                save_history(db, tape)
        review = client.get(short).raise_for_status().json()["forward"]
        completed, = review["entries"]
        self.assertEqual(completed["saved"], saved["saved"])
        self.assertEqual(completed["status"], "complete")
        self.assertTrue(completed["correct"])
        self.assertEqual(completed["entryOpen"], stock.bars[-5].open)
        self.assertEqual(completed["endClose"], stock.bars[-1].close)
        frozen = FrozenCall.model_validate(saved["saved"])
        stock_map = {b.sessionDate: b for b in stock.bars}
        spy_map = {b.sessionDate: b for b in spy.bars}
        stock_map[NOW.date()].close /= 2
        self.assertEqual(evaluate(frozen, stock_map, spy_map, self.now.date(), 5).status, "revised")
        stock.bars[-2].split = 2
        self.assertEqual(evaluate(frozen, stock_map, spy_map, self.now.date(), 5).status, "complete")
        spy_map[NOW.date()].close += 1
        self.assertEqual(evaluate(frozen, stock_map, spy_map, self.now.date(), 5).status, "revised")
