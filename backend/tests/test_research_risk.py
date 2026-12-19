from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import stdev
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.demo import DemoUsEquityProvider
from backend.market import overview_for
from backend.models import DailyBar
from backend.research_macro_events import Release
from backend.research_mcp import earnings_analysis, market_signals, portfolio_risk
from backend.research_metrics import PortfolioPosition, prediction_close_at
from backend.research_fomc import PolicyDecision
from backend.research_public import PublicBatch, RealYieldDay, decision_key, refresh_feed, snapshot_feed
from backend.research_rates import TreasuryDay
from backend.research_risk import _risk_inputs, chaikin_flow, portfolio_review, risk_groups
from backend.research_store import ResearchStore


NOW = datetime(2026, 12, 2, 16, tzinfo=UTC)
ROOT = "/api/v1/research"
QQQ, MU = "XNAS:QQQ", "XNAS:MU"


def series(key, prices, *, source="demo", skip=0):
    provider = DemoUsEquityProvider()
    instrument = next(i for i in provider.instruments() if i.id == key)
    overview = overview_for(instrument, provider.snapshot(key))
    bars = overview.bars[:len(overview.bars)-skip][-len(prices):]
    result = [DailyBar(sessionDate=bar.sessionDate, open=price, high=price, low=price, close=price, volume=100)
              for bar, price in zip(bars, prices)]
    return overview.model_copy(update={"bars": result, "marketMeta": overview.marketMeta.model_copy(update={"source": source})})


def group_for(snapshots, periods=3):
    rows = [PortfolioPosition(instrumentId=key, quantity=1) for key in snapshots]
    return risk_groups(rows, snapshots, NOW, periods)


class RiskTest(TestCase):
    def test_policy_review_reads_a_separate_optional_archive_without_writing_or_looking_ahead(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        public = ResearchStore(folder / "public.sqlite3")
        personal = ResearchStore(folder / "personal.sqlite3")
        ledger = SimpleNamespace(revision=1, positions=[PortfolioPosition(instrumentId=QQQ, quantity=1)])
        snapshot = series(QQQ, [100, 90, 105, 104, 110, 115, 112], source="test-market")
        days = [bar.sessionDate for bar in snapshot.bars]
        self.enterContext(patch.object(personal, "priced_ledger", return_value=(ledger, {QQQ: snapshot})))

        def review(at=NOW):
            return portfolio_review(personal, at, 6, 30, public_store=public).groups[0].fomcReactions

        self.assertFalse(review())
        self.assertFalse(public.path.exists())
        with patch("backend.research_public.fetch_public", side_effect=[
            PublicBatch(facts=[], fingerprint="calendar", meetings=[days[1]]),
            PublicBatch(facts=[], fingerprint="rates", rates=[
                TreasuryDay(sessionDate=day, tenYearPct=4 + i * .02, twoYearPct=3) for i, day in enumerate(days)
            ]),
            PublicBatch(facts=[], fingerprint="decision", decision=PolicyDecision(
                dateOfStatement=days[1], lowerBp=375, upperBp=400, changeBp=0)),
        ]) as fetch:
            refresh_feed(public, "fomc", NOW)
            refresh_feed(public, "treasury", NOW + timedelta(seconds=1))
            self.assertFalse(review(NOW - timedelta(seconds=1)))
            self.assertIsNone(review()[0].tenYearD0Bp)
            self.assertEqual(review(NOW + timedelta(seconds=1))[0].tenYearD5Bp, 12)
            refresh_feed(public, decision_key(days[1]), NOW + timedelta(seconds=2))
            self.assertIsNone(review(NOW + timedelta(seconds=1))[0].decision)
            event = review(NOW + timedelta(seconds=2))[0]
            self.assertEqual(event.decision.changeBp, 0)
            self.assertEqual(event.twoYearD0Bp, 0)
            self.assertEqual(fetch.call_count, 3)
        with personal.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM public_research_feed").fetchone()[0], 0)

    def test_public_refresh_during_portfolio_read_never_mixes_two_wal_snapshots(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        public = ResearchStore(folder / "public.sqlite3")
        days = [date(2026, 11, 27), date(2026, 11, 30)]
        nominal = PublicBatch(facts=[], fingerprint="nominal", rates=[
            TreasuryDay(sessionDate=d, twoYearPct=3, tenYearPct=4) for d in days])
        real = PublicBatch(facts=[], fingerprint="old", tips=[RealYieldDay(sessionDate=days[0], realPct=2)])
        revised = PublicBatch(facts=[], fingerprint="update", tips=[RealYieldDay(sessionDate=d, realPct=2.1) for d in days])
        with patch("backend.research_public.fetch_public", side_effect=[nominal, real, revised]) as fetch:
            refresh_feed(public, "treasury", NOW - timedelta(days=1))
            refresh_feed(public, "tips", NOW - timedelta(days=1))

            def concurrent_commit(db, key, now):
                row = snapshot_feed(db, key, now)
                if key == "treasury":
                    refresh_feed(public, "tips", NOW)
                return row

            with patch("backend.research_risk.snapshot_feed", side_effect=concurrent_commit):
                info, _, tips, _, _ = _risk_inputs(public, NOW)
            self.assertEqual(info[1].observations, 1)
            self.assertEqual(tips, real.tips)
            self.assertEqual(_risk_inputs(public, NOW)[2], revised.tips)
            self.assertEqual(fetch.call_count, 3)

    def test_invalid_public_file_or_duplicate_curve_keeps_portfolio_available(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        personal = ResearchStore(folder / "positions.sqlite3")
        public = ResearchStore(folder / "public.sqlite3")
        ledger = SimpleNamespace(revision=1, positions=[PortfolioPosition(instrumentId=QQQ, quantity=1)])
        snapshot = series(QQQ, [100, 95, 96, 97], source="market")
        self.enterContext(patch.object(personal, "priced_ledger", return_value=(ledger, {QQQ: snapshot})))
        point = TreasuryDay(sessionDate=NOW.date(), twoYearPct=4, tenYearPct=4)
        with patch("backend.research_public.fetch_public",
                   return_value=PublicBatch(facts=[], fingerprint="bad", rates=[point, point])):
            refresh_feed(public, "treasury", NOW)
        corrupt = folder / "garbage.sqlite3"
        corrupt.write_bytes(b"not a sqlite database")
        for source in (public, ResearchStore(corrupt, read_only=True)):
            report = portfolio_review(personal, NOW, 3, 10, public_store=source)
            self.assertIsNone(report.groups[0].rateExposure)
            self.assertAlmostEqual(report.groups[0].maxDrawdownPct, -5)
            self.assertEqual(report.publicSources[0].state, "unavailable")
            self.assertEqual(report.publicSources[0].observations, 0)

    def test_statement_days_use_equity_sessions_and_exact_yield_endpoints(self):
        prices = [100, 90, 105, 104, 110, 115, 112, 108]
        snapshot = series(QQQ, prices, source="test-market")
        days = [bar.sessionDate for bar in snapshot.bars]
        rates = [TreasuryDay(sessionDate=days[i], tenYearPct=4 + .01 * i, twoYearPct=4) for i in (0, 6, 7)]
        positions = [PortfolioPosition(instrumentId=key, quantity=1) for key in (QQQ, MU)]
        groups, _ = risk_groups(positions, {QQQ: snapshot, MU: series(MU, prices)}, NOW, 7, rates=rates,
                                meetings=[days[0], days[1], days[-1]])
        live, demo = groups
        self.assertFalse(demo.fomcReactions)
        latest, complete = live.fomcReactions
        self.assertEqual((complete.baseDate, complete.dayZero, complete.dayFive), (days[0], days[1], days[6]))
        self.assertAlmostEqual(complete.returnD0Pct, -10)
        self.assertAlmostEqual(complete.returnD5Pct, 12)
        self.assertAlmostEqual(complete.afterD0Pct, (112 / 90 - 1) * 100)
        self.assertAlmostEqual((1 + complete.returnD0Pct / 100) * (1 + complete.afterD0Pct / 100), 1.12)
        self.assertIsNone(latest.afterD0Pct)
        self.assertIsNone(complete.twoYearD0Bp)
        self.assertEqual(complete.twoYearD5Bp, 0)
        self.assertAlmostEqual(complete.contributionPp, -10)
        self.assertIsNone(complete.tenYearD0Bp)
        self.assertEqual(complete.tenYearD5Bp, 6)
        self.assertEqual(latest.tenYearD0Bp, 1)
        self.assertIsNone(latest.tenYearD5Bp)
        self.assertIsNone(latest.returnD5Pct)
        self.assertIsNone(latest.dayFive)

    def test_rate_exposure_never_mixes_synthetic_data_and_real_yields(self):
        prices = [100, 99, 103, 102, 101] * 5
        snapshots = {QQQ: series(QQQ, prices, source="test-market"), MU: series(MU, prices)}
        positions = [PortfolioPosition(instrumentId=key, quantity=1) for key in snapshots]
        rates = [TreasuryDay(sessionDate=bar.sessionDate, twoYearPct=4, tenYearPct=4.2 + .03 * (i % 3))
                 for i, bar in enumerate(snapshots[QQQ].bars)]
        tips = [RealYieldDay(sessionDate=r.sessionDate, realPct=2 + .02 * (i % 5)) for i, r in enumerate(rates)]
        live, demo = risk_groups(positions, snapshots, NOW, 24, rates=rates, tips=tips)[0]
        self.assertFalse(live.demo)
        self.assertEqual(live.rateExposure.paired, 24)
        self.assertIsNotNone(live.rateExposure.correlation)
        self.assertTrue(demo.demo)
        self.assertIsNone(demo.rateExposure)
        self.assertIsNone(demo.rateFactors)
        self.assertEqual(live.rateFactors.paired, 24)
        self.assertIsNotNone(live.rateFactors.real)

    def test_joint_rate_factors_require_both_archived_feeds_available_at_review_time(self):
        personal, public = ResearchStore(), ResearchStore()
        self.addCleanup(personal.close)
        self.addCleanup(public.close)
        snapshot = series(QQQ, [100, 99, 103, 102, 101] * 5, source="test-market")
        ledger = SimpleNamespace(revision=1, positions=[PortfolioPosition(instrumentId=QQQ, quantity=1)])
        self.enterContext(patch.object(personal, "priced_ledger", return_value=(ledger, {QQQ: snapshot})))
        dates = [b.sessionDate for b in snapshot.bars]
        rates = [TreasuryDay(sessionDate=d, twoYearPct=4, tenYearPct=4.2 + .03 * (i % 3))
                 for i, d in enumerate(dates)]
        tips = [RealYieldDay(sessionDate=d, realPct=2 + .02 * (i % 5)) for i, d in enumerate(dates)]
        later = NOW + timedelta(seconds=1)
        with patch("backend.research_public.fetch_public", side_effect=[
            PublicBatch(facts=[], fingerprint="rates", rates=rates), PublicBatch(facts=[], fingerprint="tips", tips=tips),
        ]) as fetch:
            refresh_feed(public, "treasury", NOW)
            refresh_feed(public, "tips", later)
            self.assertIsNone(portfolio_review(personal, NOW, 24, 30, public_store=public).groups[0].rateFactors)
            group = portfolio_review(personal, later, 24, 30, public_store=public).groups[0]
            self.assertEqual(group.rateFactors.paired, 24)
            self.assertEqual(fetch.call_count, 2)

    def test_chaikin_respects_weights_missing_volume_and_flat_days(self):
        def bar(close, volume, high=3):
            return DailyBar(sessionDate=date(2026, 1, 2), open=1, high=high, low=1, close=close, volume=volume)
        bars = [bar(3, 3), bar(1, 1), bar(1, 1, 1)]
        self.assertAlmostEqual(chaikin_flow(bars, 3), 0.4)
        self.assertAlmostEqual(chaikin_flow(bars, 2), -0.5)
        self.assertIsNone(chaikin_flow(bars, 4))
        self.assertIsNone(chaikin_flow([bar(2, 0)], 1))
        self.assertIsNone(chaikin_flow([bar(1, None), *bars], 4))

    def test_current_weight_rebalanced_path_and_attribution(self):
        groups, missing = group_for({QQQ: series(QQQ, [100, 80, 100, 90]), MU: series(MU, [90] * 4)})
        self.assertFalse(missing)
        group, = groups
        self.assertEqual(group.marketValue, 180)
        self.assertAlmostEqual(group.volatilityPct, stdev([-0.10, 0.125, -0.05]) * 252 ** 0.5 * 100)
        self.assertAlmostEqual(group.maxDrawdownPct, -10)
        self.assertAlmostEqual(group.worstReturnPct, -10)
        self.assertAlmostEqual(group.members[0].contributionPct, 100)
        self.assertEqual(group.members[1].contributionPct, 0)
        self.assertEqual(group.members[1].weightPct, 50)

    def test_replay_returns_rebuild_every_day_without_adding_private_fields_to_the_mcp(self):
        group = group_for({MU: series(MU, [40, 22, 30, 35]), QQQ: series(QQQ, [66, 61, 73, 35])})[0][0]
        for i, day in enumerate(group.path[1:]):
            actual = sum(row.weightPct * row.dailyReturnsPct[i] / 100 for row in group.members)
            self.assertAlmostEqual(actual, day.changePct)
        short = group_for({MU: series(MU, [5, 6])})[0][0]
        self.assertIsNone(short.members[0].dailyReturnsPct)

    def test_drawdown_selection_and_recovery_follow_deepest_episode(self):
        group, = group_for({QQQ: series(QQQ, [100, 110, 99, 110, 88, 98, 110])}, 6)[0]
        dates = [p.sessionDate for p in group.path]
        self.assertEqual((group.peakDate, group.troughDate, group.recoveryDate), (dates[3], dates[4], dates[6]))
        self.assertIsNone(group.path[0].changePct)
        self.assertAlmostEqual(group.path[4].drawdownPct, -20)
        self.assertAlmostEqual(group.path[-1].drawdownPct, 0)
        self.assertAlmostEqual(group.weakDayMeanPct, -20)
        self.assertEqual([point.sessionDate for point in group.path if point.weakDay], [dates[4]])
        group, = group_for({QQQ: series(QQQ, [100, 90, 110, 66])})[0]
        self.assertIsNone(group.recoveryDate)
        self.assertAlmostEqual(group.maxDrawdownPct, -40)

    def test_weak_days_use_same_rows_for_every_member_and_ties_take_earliest(self):
        group, = group_for({QQQ: series(QQQ, [100, 80, 100, 90]), MU: series(MU, [90] * 4)})[0]
        self.assertAlmostEqual(sum(m.weakDayContributionPp for m in group.members), group.weakDayMeanPct)
        self.assertAlmostEqual(group.members[0].weakDayContributionPp, -10)
        self.assertAlmostEqual(group.members[1].weakDayContributionPp, 0)
        flat, = group_for({QQQ: series(QQQ, [100] * 22)}, 21)[0]
        self.assertEqual([i for i, row in enumerate(flat.path) if row.weakDay], [1, 2])
        self.assertIsNone(flat.peakDate)
        self.assertIsNone(flat.troughDate)
        self.assertEqual(flat.weakDayMeanPct, 0)

    def test_cpi_uses_first_close_after_release_and_does_not_fill_partial_windows(self):
        prices = [100, 90, 105, 104, 110, 115, 112, 108]
        snapshot = series(QQQ, prices, source="test-market")
        days = [bar.sessionDate for bar in snapshot.bars]
        instant = prediction_close_at("equity", days[1])
        release = Release(reference_month="2026-10", source_url="https://example.org/cpi", content_hash="fixture",
                          status="released", time_precision="instant", released_at=instant)
        def reactions(events):
            group, = risk_groups([PortfolioPosition(instrumentId=QQQ, quantity=1)], {QQQ: snapshot}, NOW, 7, events)[0]
            return group.cpiReactions
        event, = reactions([release])
        self.assertEqual((event.baseDate, event.dayZero, event.largestMover), (days[1], days[2], QQQ))
        self.assertAlmostEqual(event.returnD0Pct, (105 / 90 - 1) * 100)
        self.assertAlmostEqual(event.returnD5Pct, 20)
        self.assertAlmostEqual(event.contributionPp, event.returnD0Pct)
        later = release.model_copy(update={"released_at": prediction_close_at("equity", days[-2])})
        self.assertIsNone(reactions([later])[0].returnD5Pct)
        self.assertFalse(reactions([release.model_copy(update={"time_precision": "date"}),
                                    release.model_copy(update={"status": "scheduled"})]))

    def test_offsetting_risk_is_signed_and_zero_volatility_has_no_share(self):
        groups, _ = group_for({QQQ: series(QQQ, [100, 80, 100, 90]), MU: series(MU, [90, 91, 90, 91])})
        a, b = groups[0].members
        self.assertLess(b.contributionPct, 0)
        self.assertAlmostEqual(a.contributionPct + b.contributionPct, 100)
        groups, _ = group_for({QQQ: series(QQQ, [100] * 4)})
        self.assertIsNone(groups[0].members[0].contributionPct)
        self.assertEqual(groups[0].maxDrawdownPct, 0)

    def test_misaligned_or_short_series_dont_silently_change_universe(self):
        left = series(QQQ, [50] * 4)
        groups, _ = group_for({QQQ: left, MU: series(MU, [1] * 4, skip=1)})
        self.assertEqual(groups[0].issue, "dates_mismatch")
        self.assertEqual(groups[0].alignedSessions, 0)
        self.assertIsNone(groups[0].marketValue)
        groups, _ = group_for({QQQ: left, MU: series(MU, [2] * 3)})
        self.assertEqual(groups[0].issue, "short_history")
        self.assertEqual(groups[0].alignedSessions, 2)
        self.assertEqual([m.availableSessions for m in groups[0].members], [3, 2])
        self.assertIsNone(groups[0].worstReturnPct)
        groups, _ = group_for({QQQ: left, MU: series(MU, [11] * 4, source="yfinance")})
        self.assertEqual([group.demo for group in groups], [False, True])
        self.assertTrue(groups[0].members[0].stale)
        self.assertEqual(group_for({QQQ: series(MU, [10] * 4)}), ([], [QQQ]))

    def test_window_diagnostics_stop_at_internal_gap_without_excluding_the_short_position(self):
        left = series(QQQ, [50] * 80)
        right = series(MU, [10] * 80)
        del right.bars[-29]
        snapshots = {QQQ: left, MU: right}
        group, = group_for(snapshots, periods=60)[0]
        self.assertEqual(group.issue, "short_history")
        self.assertEqual(group.alignedSessions, 27)
        self.assertEqual([m.availableSessions for m in group.members], [60, 27])
        self.assertEqual(group.members[1].windowStart, right.bars[-28].sessionDate)
        self.assertIsNone(group.path)
        shortened, = group_for(snapshots, periods=group.alignedSessions)[0]
        self.assertEqual(shortened.start, group.members[1].windowStart)
        self.assertIsNone(shortened.issue)
        self.assertEqual(len(shortened.path), 28)
        self.assertEqual(len(shortened.members), 2)


class RiskApiTest(TestCase):
    def setUp(self):
        self.now = NOW
        self.path = Path(self.enterContext(TemporaryDirectory())) / "archive.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
            "RICHMAN_RESEARCH_DB": str(self.path),
        }, clear=True))
        self.app = create_app(crypto_provider=CryptoMarketProvider(), research_store=ResearchStore(self.path))
        self.app.state.research.now = lambda: self.now
        self.client = self.enterContext(TestClient(self.app))

    def review(self, **params):
        response = self.client.get(f"{ROOT}/portfolio/risk", params=params).raise_for_status()
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def test_mcp_never_exposes_real_or_personal_data_by_default(self):
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": MU, "quantity": 17}).raise_for_status()
        self.client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
        self.assertEqual(portfolio_risk(), {"status": "restricted"})
        self.assertNotIn("closeHistory", market_signals(MU)["rows"][0])
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}):
            self.assertEqual(earnings_analysis(MU), {"status": "restricted"})
        with patch.dict("os.environ", {"RICHMAN_MCP_LOCAL_DATA": "1"}):
            member = portfolio_risk()["groups"][0]["members"][0]
            self.assertEqual(member["instrumentId"], MU)
            self.assertNotIn("dailyReturnsPct", member)

    def test_trades_include_closed_positions_and_full_window_only(self):
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": MU, "quantity": 3}).raise_for_status()
        for revision in range(1, 23):
            self.client.post(f"{ROOT}/portfolio/trades", json={
                "instrumentId": QQQ, "quantity": 1, "side": "buy" if revision % 2 else "sell",
                "price": 10 if revision % 2 else 12, "fee": 0.1, "revision": revision,
            }).raise_for_status()
        self.now += timedelta(days=7)
        review = self.review(days=7)
        self.assertEqual(review["missing"], [MU])
        self.assertEqual(review["flows"], [{"currency": "USD", "instrumentId": QQQ, "trades": 22,
                                           "bought": 110, "sold": 132, "fees": 2.2, "netInvested": -19.8}])
        self.now += timedelta(microseconds=1)
        self.assertEqual(self.review(days=7)["flows"], [])
        self.assertEqual(self.client.get(f"{ROOT}/portfolio/risk?sessions=2").status_code, 422)

    def test_offline_risk_matches_screener_and_does_not_refresh(self):
        for key in (MU, QQQ, "CRYPTO:BTC-USD", "CRYPTO:ETH-USDT"):
            self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": key, "quantity": 1}).raise_for_status()
        self.client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
        with patch.object(self.app.state.research, "overview", side_effect=AssertionError("no live data")):
            review = self.review()
            screen = self.client.get(f"{ROOT}/screener").raise_for_status().json()
        self.assertEqual(len(review["groups"]), 3)
        self.assertFalse(review["missing"])
        equity = next(group for group in review["groups"] if group["assetClass"] == "equity")
        self.assertTrue(equity["demo"])
        self.assertIsNone(equity["issue"])
        self.assertAlmostEqual(sum(m["contributionPct"] for m in equity["members"]), 100)
        for member in equity["members"]:
            row = next(r for r in screen["rows"] if r["instrumentId"] == member["instrumentId"])
            self.assertIsNotNone(row["cmf20"])
            self.assertEqual(row["cmf20"], member["cmf20"])
