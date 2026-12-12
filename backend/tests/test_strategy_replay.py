from datetime import UTC, date, datetime, time, timedelta
from unittest import TestCase

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CRYPTO_INSTRUMENTS
from backend.demo import DemoUsEquityProvider
from backend.models import DailyBar, Overview, SourceMeta
from backend.research_metrics import backtest_direction


def day(number: int) -> date:
    return date(2026, 1, number)


def history(closes: list[int]) -> Overview:
    through = datetime.combine(day(len(closes) + 1), time.min, UTC)
    return Overview(
        instrument=CRYPTO_INSTRUMENTS[0], snapshotId="0" * 64, indicators=[], news=[], evidence=[],
        bars=[DailyBar(sessionDate=day(i), open=price, high=price, low=price, close=price, volume=None)
              for i, price in enumerate(closes, start=1)],
        marketMeta=SourceMeta(source="coinbase", fetchedAt=through, through=through, status="fresh"),
        newsMeta=SourceMeta(source="none", fetchedAt=None, through=None, status="empty"),
    )


class StrategyReplayTest(TestCase):
    def test_disjoint_trades_reinvest_after_exit_and_pay_each_side_once(self):
        replay = backtest_direction(history([90, 100, 110, 120, 130, 140, 150, 160]), 2, 1, fee_bps_per_side=10)
        self.assertEqual(replay.sampleCount, 4)
        full = replay.strategy.full
        self.assertEqual((full.tradeCount, full.retrospectiveCount, full.overlapCount), (2, 2, 2))
        self.assertEqual([p.entrySignalDate for p in full.equityCurve if p.entrySignalDate], [day(2), day(4)])
        first = 130 / 110 - 0.001 * (1 + 130 / 110)
        second = 150 / 130 - 0.001 * (1 + 150 / 130)
        self.assertAlmostEqual(full.equityCurve[2].strategy, 0.999)
        self.assertAlmostEqual(full.equityCurve[4].strategy, first * 0.999)
        self.assertAlmostEqual(full.equityCurve[-1].strategy, first * second)
        self.assertAlmostEqual(full.netReturnRatio, first * second - 1)
        self.assertAlmostEqual(full.benchmarkReturnRatio, 160 / 90 - 1 - 0.001 * (1 + 160 / 90))
        self.assertAlmostEqual(full.excessReturnRatio, full.netReturnRatio - full.benchmarkReturnRatio)

    def test_drawdown_includes_intermediate_closes_and_entry_cost(self):
        full = backtest_direction(history([90, 100, 100, 80, 120]), 2, 1, fee_bps_per_side=100).strategy.full
        self.assertAlmostEqual(full.netReturnRatio, 0.178)
        self.assertAlmostEqual(full.maxDrawdownRatio, -0.21)
        self.assertAlmostEqual(full.equityCurve[3].drawdownRatio, -0.21)
        self.assertAlmostEqual(full.equityCurve[-1].drawdownRatio, 0)
        self.assertAlmostEqual(full.benchmarkMaxDrawdownRatio, (80 / 90 - 0.01) / (100 / 90 - 0.01) - 1)

    def test_short_loss_cannot_revive_a_depleted_account(self):
        full = backtest_direction(history([120, 110, 100, 220, 80, 70, 65]), 2, 1).strategy.full
        self.assertEqual((full.tradeCount, full.depletedOn), (1, day(4)))
        self.assertEqual([row.strategy for row in full.equityCurve[3:]], [0] * 4)
        self.assertEqual((full.netReturnRatio, full.maxDrawdownRatio), (-1, -1))

    def test_holdout_restarts_with_its_own_lookback_prices_and_capital(self):
        prices = list(range(100, 112))
        replay = backtest_direction(history(prices), 1, 1, split_date=day(6))
        strategy = replay.strategy
        self.assertEqual((replay.sampleCount, strategy.crossingCount), (9, 3))
        early, later = strategy.inSample, strategy.outOfSample
        self.assertEqual((early.endDate, later.startDate), (day(6), day(7)))
        self.assertEqual((early.tradeCount, later.tradeCount), (3, 3))
        self.assertEqual(later.equityCurve[0].strategy, 1)
        self.assertEqual(later.equityCurve[2].entrySignalDate, day(8))
        self.assertAlmostEqual(later.netReturnRatio, 111 / 108 - 1)
        self.assertAlmostEqual(later.benchmarkReturnRatio, 111 / 106 - 1)
        self.assertEqual(backtest_direction(history(prices[:6] + [99] * 6), 1, 1, split_date=day(6)).strategy.inSample, early)
        self.assertEqual(backtest_direction(history([99] * 6 + prices[6:]), 1, 1, split_date=day(6)).strategy.outOfSample, later)

    def test_strict_mode_only_trades_signals_known_before_the_entry_close(self):
        prices = list(range(100, 112))
        versions = [history(prices[:i]) for i in range(8, 11)]
        archives = [(item.marketMeta.fetchedAt + timedelta(minutes=1), item) for item in versions]
        result = backtest_direction(history(prices), 1, 1, archives=archives, split_date=day(6), point_in_time_only=True)
        self.assertEqual((result.retrospective.sampleCount, result.pointInTime.sampleCount), (6, 3))
        self.assertEqual((result.strategy.full.tradeCount, result.strategy.full.retrospectiveCount), (3, 0))
        self.assertEqual(result.strategy.inSample.equityCurve, [])
        self.assertIsNone(result.strategy.inSample.netReturnRatio)
        self.assertEqual(result.strategy.outOfSample.tradeCount, 3)

    def test_empty_history_and_absent_signals_do_not_imply_zero_returns(self):
        for closes in ([], [100], [100] * 5):
            result = backtest_direction(history(closes), 1, 1)
            self.assertEqual(result.strategy.full.equityCurve, [])
            self.assertIsNone(result.strategy.full.maxDrawdownRatio)
            self.assertIsNone(result.strategy.outOfSample.netReturnRatio)

    def test_api_defaults_split_and_explicit_filters(self):
        path = "/api/v1/research/lab/backtest"
        params = {"instrument": "XNAS:AAPL", "lookback": 1, "horizon": 5, "feeBpsPerSide": 8}
        with TestClient(create_app(provider=DemoUsEquityProvider())) as client:
            result = client.get(path, params=params).raise_for_status().json()
            strategy = result["strategy"]
            curve = strategy["full"]["equityCurve"]
            self.assertEqual(strategy["splitDate"], curve[len(curve) * 7 // 10 - 1]["sessionDate"])
            self.assertGreater(strategy["outOfSample"]["tradeCount"], 0)
            self.assertEqual(result["feeBpsPerSide"], 8)
            strict = client.get(path, params={**params, "pointInTimeOnly": True, "splitDate": "2026-06-01"}).raise_for_status().json()
            self.assertEqual(strict["strategy"]["splitDate"], "2026-06-01")
            self.assertEqual(strict["samples"], result["samples"])
            self.assertTrue(strict["strategy"]["pointInTimeOnly"])
            self.assertEqual(strict["strategy"]["full"]["tradeCount"], 0)
            self.assertEqual(client.get(path, params={**params, "splitDate": "invalid"}).status_code, 422)
