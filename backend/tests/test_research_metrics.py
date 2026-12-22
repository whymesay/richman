from datetime import UTC, date, datetime, timedelta
from unittest import TestCase

from pydantic import ValidationError

from backend.models import DailyBar, Instrument, Overview, SourceMeta
from backend.research_metrics import (
    PortfolioPosition,
    Prediction,
    PredictionDraft,
    analyze_portfolio,
    backtest_direction,
    evaluate_prediction,
    pending_prediction_status,
    prediction_window,
    summarize_predictions,
)


A, B, INDEX = "XNAS:AAPL", "XNYS:JPM", "XNAS:QQQ"
BTC, ETH = "CRYPTO:BTC-USD", "CRYPTO:ETH-USDT"


def july(day):
    return date(2024, 7, day)


def utc(day, hour=20):
    return datetime(2024, 7, day, hour, tzinfo=UTC)


def bar(day, close, *, low=None, high=None):
    return DailyBar(
        sessionDate=july(day), open=close, close=close, low=close if low is None else low,
        high=close if high is None else high, volume=None,
    )


def overview(instrument, bars, *, through=None, fetched_at=None, source="alpaca", status="fresh"):
    crypto = instrument.startswith("CRYPTO:")
    symbol = instrument.partition(":")[2]
    quote = symbol.partition("-")[2] if crypto else "USD"
    if through is None and bars:
        day = max(row.sessionDate.day for row in bars)
        through = utc(day + 1, 0) if crypto else utc(day, 17 if day == 3 else 20)
    return Overview(
        instrument=Instrument(
            id=instrument, symbol=symbol, name=symbol, mic=None if crypto else instrument.partition(":")[0],
            assetClass="crypto" if crypto else "equity", timezone="UTC" if crypto else "America/New_York",
            currency=quote, quote=quote if crypto else None,
        ),
        bars=bars, indicators=[], news=[], evidence=[], snapshotId="0" * 64,
        marketMeta=SourceMeta(
            source=source, fetchedAt=fetched_at or (through + timedelta(hours=1) if through else None),
            through=through, status=status,
        ),
        newsMeta=SourceMeta(source="none", fetchedAt=None, through=None, status="empty"),
    )


def prediction(**changes):
    return Prediction.model_validate({
        "id": "p1", "instrumentId": A, "createdAt": utc(3, 17), "baselineDate": july(3), "baselineClose": 100,
        "horizon": 2, "direction": "bullish", "probability": 0.8, "source": "alpaca", "benchmarkId": INDEX,
        **changes,
    })


class PredictionMetricsTest(TestCase):
    def test_exact_maturity_over_holiday_and_weekend(self):
        forecast = prediction()
        bars = [bar(3, 100, low=1), bar(4, 1), bar(5, 110, low=95), bar(8, 112), bar(9, 1)]
        benchmark = overview(INDEX, [bar(3, 200), bar(8, 210)], source="massive")
        result = evaluate_prediction(forecast, overview(A, bars[::-1]), benchmark)
        self.assertEqual((result.entryDate, result.entryAt, result.endDate), (july(3), utc(3, 17), july(8)))
        self.assertTrue(result.hit)
        self.assertAlmostEqual(result.returnRatio, 0.12)
        self.assertAlmostEqual(result.benchmarkReturnRatio, 0.05)
        self.assertAlmostEqual(result.relativeReturnRatio, 0.07)
        self.assertAlmostEqual(result.maxAdverseExcursionRatio, 0.05)
        self.assertAlmostEqual(result.brierScore, 0.04)
        self.assertIsNone(evaluate_prediction(forecast, overview(A, bars, through=utc(8, 19)), benchmark))
        self.assertIsNone(evaluate_prediction(forecast, overview(A, bars, fetched_at=utc(8, 19)), benchmark))

    def test_chart_gaps_and_source_changes_do_not_move_expiry(self):
        forecast = prediction()
        valid = [bar(3, 100), bar(5, 100), bar(8, 100), bar(9, 120), bar(10, 130)]
        for bad in (
            overview(A, [valid[0], *valid[2:]]), overview(A, [*valid, bar(5, 101)]),
            overview(A, valid, source="massive"), overview(B, valid),
            overview(A, [bar(3, 99), *valid[1:]]), overview(A, valid, status="unavailable"),
        ):
            with self.subTest(overview=bad):
                self.assertIsNone(evaluate_prediction(forecast, bad, None))
        result = evaluate_prediction(forecast, overview(A, valid, status="stale"), overview(INDEX, [bar(3, 200)]))
        self.assertEqual(result.endDate, july(8))
        self.assertFalse(result.hit)
        self.assertEqual(result.returnRatio, 0)
        self.assertIsNone(result.benchmarkReturnRatio)
        self.assertIsNone(result.relativeReturnRatio)
        self.assertAlmostEqual(result.brierScore, 0.64)

    def test_intraday_publication_uses_next_full_window(self):
        asset = overview(A, [bar(2, 100), bar(3, 40, high=150), bar(5, 36, high=44), bar(8, 10)])
        forecast = prediction(baselineDate=july(2), createdAt=utc(3, 15), direction="bearish", horizon=1)
        result = evaluate_prediction(forecast, asset, None)
        self.assertEqual((result.entryAt, result.endDate), (utc(3, 17), july(5)))
        self.assertAlmostEqual(result.returnRatio, -0.10)
        self.assertAlmostEqual(result.maxAdverseExcursionRatio, 0.10)
        self.assertTrue(result.hit)
        future_baseline = prediction(baselineDate=july(3), baselineClose=40, createdAt=utc(3, 15), horizon=1)
        self.assertIsNone(evaluate_prediction(future_baseline, asset, None))
        self.assertIsNone(evaluate_prediction(
            forecast, overview(A, [bar(2, 100), bar(5, 36), bar(8, 10)]), None,
        ))
        before_open = prediction(baselineDate=july(2), createdAt=utc(3, 12), horizon=1)
        self.assertEqual(evaluate_prediction(before_open, asset, None).endAt, utc(3, 17))

    def test_publication_at_open_moves_simulated_entry_to_next_session(self):
        published = utc(3, 13).replace(minute=30)
        window = prediction_window("equity", published, 1)
        self.assertEqual((window.firstDate, window.firstOpenAt, window.endAt), (july(5), utc(5, 13).replace(minute=30), utc(5)))
        invalid = prediction(createdAt=published, baselineDate=july(3), horizon=1, window=window)
        self.assertEqual(pending_prediction_status(invalid, "equity", utc(8), lambda _: None), "unscorable")

        crypto = prediction_window("crypto", utc(6, 0), 1)
        self.assertEqual((crypto.firstDate, crypto.firstOpenAt, crypto.endAt), (july(7), utc(7, 0), utc(8, 0)))

    def test_maximum_horizon_crosses_exchange_calendar_year_boundary(self):
        published = datetime(2026, 11, 24, 13, tzinfo=UTC)
        window = prediction_window("equity", published, 60)
        self.assertEqual(window.firstOpenAt, datetime(2026, 11, 24, 14, 30, tzinfo=UTC))
        self.assertEqual(window.endAt, datetime(2027, 2, 22, 21, tzinfo=UTC))

    def test_crypto_utc_weekend_windows_and_benchmark_alignment(self):
        forecast = prediction(
            instrumentId=BTC, benchmarkId=ETH, createdAt=utc(6, 0), baselineDate=july(5), source="coinbase",
        )
        asset = overview(BTC, [bar(5, 100), bar(6, 102), bar(7, 110)], source="coinbase")
        different_quote = overview(ETH, [bar(5, 100), bar(6, 101), bar(7, 102)], source="okx")
        cross_market = overview(INDEX, [bar(5, 100), bar(8, 120)])
        equity_benchmark = prediction(**{**forecast.model_dump(), "benchmarkId": INDEX})
        for result in (
            evaluate_prediction(forecast, asset, different_quote),
            evaluate_prediction(equity_benchmark, asset, cross_market),
        ):
            self.assertEqual((result.endDate, result.endAt), (july(7), utc(8, 0)))
            self.assertIsNone(result.relativeReturnRatio)
        same_quote = overview("CRYPTO:ETH-USD", [bar(5, 200), bar(7, 206)], source="massive")
        pinned = prediction(**{**forecast.model_dump(), "benchmarkId": same_quote.instrument.id})
        self.assertAlmostEqual(evaluate_prediction(pinned, asset, same_quote).relativeReturnRatio, 0.07)
        self.assertIsNone(evaluate_prediction(forecast, asset, same_quote).relativeReturnRatio)
        self.assertIsNone(evaluate_prediction(
            forecast, overview(BTC, [bar(5, 100), bar(7, 110), bar(8, 120)], source="coinbase"), None,
        ))

    def test_summary_uses_evaluated_samples_and_fixed_probability_boundaries(self):
        predictions = [
            prediction(id="hit", probability=0.8, signalType="news", modelVersion="v1"),
            prediction(id="miss", probability=0.2, direction="bearish", signalType="news", modelVersion="v2"),
            prediction(id="certain", probability=1, modelVersion="v1"),
            prediction(id="pending", probability=0, modelVersion="v2"),
        ]
        asset = overview(A, [bar(3, 100), bar(5, 99), bar(8, 110)])
        benchmark = overview(INDEX, [bar(3, 100), bar(8, 105)])
        evaluations = {
            row.id: evaluate_prediction(row, asset, benchmark if row.id == "hit" else None) for row in predictions[:3]
        }
        evaluations["pending"] = evaluations["hit"]
        stats = summarize_predictions(predictions, evaluations)
        self.assertEqual((stats.sampleCount, stats.evaluatedCount, stats.benchmarkCount), (4, 3, 1))
        self.assertAlmostEqual(stats.hitRate, 2 / 3)
        self.assertAlmostEqual(stats.brierScore, 0.08 / 3)
        self.assertAlmostEqual(stats.meanRelativeReturnRatio, 0.05)
        self.assertAlmostEqual(stats.meanMaxAdverseExcursionRatio, 0.02 / 3 + 0.1 / 3)
        self.assertEqual([bucket.sampleCount for bucket in stats.calibration], [0, 1, 0, 0, 2])
        self.assertIsNone(stats.calibration[0].meanProbability)
        self.assertAlmostEqual(stats.calibration[-1].meanProbability, 0.9)
        self.assertEqual(stats.calibration[-1].hitRate, 1)
        self.assertEqual(stats.bySignalType["news"].sampleCount, 2)
        self.assertEqual(stats.byModelVersion["v2"].evaluatedCount, 1)
        self.assertIsNone(stats.byModelVersion["v2"].meanRelativeReturnRatio)
        self.assertIsNone(summarize_predictions([], {}).hitRate)


class BacktestTest(TestCase):
    def test_signal_precedes_entry_and_excursion_only_reads_following_bars(self):
        before = [bar(1, 98), bar(2, 100), bar(3, 102), bar(5, 200, low=1, high=500)]
        after = [bar(8, 190, low=185), bar(9, 220)]
        result = backtest_direction(overview(A, before + after), horizon=2, lookback=2)
        self.assertEqual(result.sampleCount, 1)
        sample = result.samples[0]
        self.assertEqual((sample.signalDate, sample.entryDate, sample.endDate), (july(3), july(5), july(9)))
        self.assertEqual((sample.direction, sample.entryClose, sample.hit), ("bullish", 200, True))
        self.assertAlmostEqual(sample.maxAdverseExcursionRatio, 0.075)
        self.assertAlmostEqual(result.meanDirectionalReturnRatio, 0.10)
        changed_future = backtest_direction(overview(A, before + [bar(8, 150), bar(9, 100)]), 2, 2)
        self.assertEqual(changed_future.samples[0].direction, "bullish")
        self.assertFalse(changed_future.samples[0].hit)
        gap = backtest_direction(overview(A, before + [bar(9, 220), bar(10, 300)]), 2, 2)
        self.assertEqual(gap.sampleCount, 0)
        self.assertIsNone(gap.hitRate)

    def test_mixed_archive_and_retrospective_samples_have_separate_statistics(self):
        first = [bar(1, 100), bar(2, 105), bar(3, 110), bar(5, 120)]
        latest = overview(A, [*first, bar(8, 90), bar(9, 99), bar(10, 95)])
        result = backtest_direction(latest, 1, 2, archives=[(utc(5, 21), overview(A, first))])
        self.assertEqual([(row.signalDate, row.retrospective) for row in result.samples], [(july(3), True), (july(5), False)])
        self.assertEqual((result.pointInTime.sampleCount, result.pointInTime.hitRate, result.pointInTime.meanDirectionalReturnRatio),
                         (1, 1, 0.10))
        self.assertEqual((result.retrospective.sampleCount, result.retrospective.hitRate, result.retrospective.meanDirectionalReturnRatio),
                         (1, 0, -0.25))


class PortfolioAnalysisTest(TestCase):
    def test_valuation_contribution_and_stress_observe_currency_and_interval(self):
        demo_id = "XNAS:DEMO"
        positions = [
            PortfolioPosition(instrumentId=A, quantity=2, entryPrice=80, sector="科技", leverage=2, thesisId="t1"),
            PortfolioPosition(instrumentId=B, quantity=4, sector="金融"),
            PortfolioPosition(instrumentId=BTC, quantity=0.1),
            PortfolioPosition(instrumentId=ETH, quantity=0.5),
            PortfolioPosition(instrumentId=demo_id, quantity=99),
            PortfolioPosition(instrumentId="UNKNOWN", quantity=1),
        ]
        result = analyze_portfolio(positions, {
            A: overview(A, [bar(5, 100), bar(8, 110)]), B: overview(B, [bar(5, 50), bar(8, 45)]),
            BTC: overview(BTC, [bar(7, 90), bar(8, 100)], source="coinbase"),
            ETH: overview(ETH, [bar(7, 50), bar(8, 60)], source="okx"),
            demo_id: overview(demo_id, [bar(5, 100), bar(8, 110)], source="demo"),
        }, overview(INDEX, [bar(5, 200), bar(8, 210)]), now=utc(9, 1))
        tech, bank, _, _, demo, missing = result.positions
        self.assertEqual((result.missingPositionCount, result.demoPositionCount, result.leveragedPositionCount), (1, 1, 1))
        self.assertEqual((demo.status, missing.status, missing.missingReason), ("demo", "missing", "overview_missing"))
        self.assertAlmostEqual(demo.day.contributionRatio, 0.10)
        self.assertEqual(result.demoByCurrency["USD"].marketValue, 10_890)
        self.assertEqual((tech.marketValue, tech.unrealizedPnl, tech.thesisId), (220, 60, "t1"))
        self.assertAlmostEqual(tech.unrealizedReturnRatio, 0.375)
        self.assertAlmostEqual(tech.day.returnRatio, 0.10)
        self.assertAlmostEqual(tech.day.contributionRatio, 0.05)
        self.assertAlmostEqual(bank.day.contributionRatio, -0.05)
        usd, usdt = result.byCurrency["USD"], result.byCurrency["USDT"]
        self.assertEqual((usd.marketValue, usdt.marketValue, usd.pricedPositionCount), (410, 30, 3))
        self.assertAlmostEqual(usd.sectorExposures["科技"].weightRatio, 220 / 410)
        equity, crypto = usd.dailyAttributions
        self.assertEqual((equity.positionCount, equity.startMarketValue, equity.pnl, equity.returnRatio), (2, 400, 0, 0))
        self.assertAlmostEqual(equity.relativeReturnRatio, -0.05)
        self.assertAlmostEqual(equity.bySector["科技"].contributionRatio, 0.05)
        self.assertEqual((crypto.positionCount, crypto.endAt), (1, utc(9, 0)))
        self.assertIsNone(crypto.benchmarkReturnRatio)
        self.assertAlmostEqual(usdt.dailyAttributions[0].returnRatio, 0.20)
        self.assertAlmostEqual(usd.scenarioImpacts["technologyDown"].pnl, -44)
        self.assertAlmostEqual(usd.scenarioImpacts["technologyUp"].returnRatio, 44 / 410)
        self.assertAlmostEqual(usd.scenarioImpacts["ratesUp"].pnl, -41.2)
        self.assertAlmostEqual(usd.scenarioImpacts["ratesDown"].pnl, 41.2)
        self.assertAlmostEqual(usdt.scenarioImpacts["ratesDown"].returnRatio, 0.06)

    def test_missing_daily_data_and_stale_data_have_distinct_coverage(self):
        gap, stale, invalid = "XNAS:GAP", "XNAS:STALE", "XNAS:INVALID"
        result = analyze_portfolio(
            [PortfolioPosition(instrumentId=key, quantity=1) for key in (gap, stale, invalid)],
            {
                gap: overview(gap, [bar(3, 100), bar(8, 110)]),
                stale: overview(stale, [bar(5, 100), bar(8, 110), bar(9, 1e300)]),
                invalid: overview(invalid, [bar(8, 110, low=111)]),
            },
            now=utc(9, 1),
        )
        self.assertEqual([row.status for row in result.positions], ["fresh", "stale", "missing"])
        self.assertEqual([row.day for row in result.positions], [None, None, None])
        self.assertEqual(result.positions[2].missingReason, "price_missing")
        self.assertEqual(result.byCurrency["USD"].marketValue, 220)
        self.assertEqual(result.byCurrency["USD"].stalePositionCount, 1)
        self.assertEqual(result.byCurrency["USD"].dailyAttributions, [])

    def test_open_position_reference_requires_a_verified_completed_close(self):
        for snapshot, verified in (
            (overview(A, [bar(8, 100)]), True),
            (overview(A, [bar(8, 100)], status="stale"), False),
            (overview(A, [bar(8, 100)], through=utc(8, 21)), False),
            (overview(A, [bar(5, 100)]), False),
            (overview(A, [bar(8, 100)], source="demo"), False),
            (None, False),
        ):
            with self.subTest(snapshot=snapshot):
                row, = analyze_portfolio(
                    [PortfolioPosition(instrumentId=A, quantity=2)], {A: snapshot} if snapshot else {},
                    now=utc(9, 15),
                ).positions
                self.assertEqual(row.verifiedClose, verified)
                self.assertNotEqual(row.status, "fresh")
                self.assertIsNone(row.day)

    def test_correlation_requires_matching_contiguous_intervals_and_variation(self):
        days = (1, 2, 3, 5, 8, 9)
        a_values = [100, 110, 105, 125, 115, 120]
        asset = overview(A, [bar(day, close) for day, close in zip(days, a_values, strict=True)])
        gapped = overview(B, [bar(day, close * 2) for day, close in zip(days, a_values, strict=True) if day != 3])
        crypto = overview(BTC, [bar(day, day * 10) for day in range(1, 10)], source="coinbase")
        benchmark = overview(INDEX, [bar(3, 1000), bar(5, 1100), bar(8, 1210), bar(9, 1331)])
        result = analyze_portfolio(
            [PortfolioPosition(instrumentId=key, quantity=1) for key in (A, B, BTC)],
            {A: asset, B: gapped, BTC: crypto}, benchmark, now=utc(10, 1),
        )
        matching = {frozenset((row.instrumentId, row.otherInstrumentId)): row for row in result.correlations}
        pair = matching[frozenset((A, B))]
        self.assertEqual(pair.sampleCount, 3)
        self.assertAlmostEqual(pair.correlation, 1.0)
        cross_market = matching[frozenset((A, BTC))]
        self.assertEqual(cross_market.sampleCount, 0)
        self.assertIsNone(cross_market.correlation)
        constant = matching[frozenset((A, INDEX))]
        self.assertEqual(constant.sampleCount, 3)
        self.assertTrue(constant.otherIsBenchmark)
        self.assertIsNone(constant.correlation)
        short = matching[frozenset((B, INDEX))]
        self.assertEqual(short.sampleCount, 2)
        self.assertIsNone(short.correlation)


class ValidationTest(TestCase):
    def test_rejects_out_of_range_and_nonfinite_inputs(self):
        for update in (
            {"horizon": 0}, {"horizon": 61}, {"horizon": True}, {"probability": float("nan")},
            {"probability": float("inf")}, {"probability": 1.01}, {"evidenceIds": ["e"] * 21},
            {"invalidationConditions": ["x" * 241]},
        ):
            with self.subTest(update=update), self.assertRaises(ValidationError):
                PredictionDraft.model_validate({"instrumentId": A, "horizon": 1, "direction": "bullish", "probability": 0.5, **update})
        for update in (
            {"quantity": float("nan")}, {"quantity": 1e300}, {"quantity": 0}, {"entryPrice": float("inf")},
            {"entryPrice": 0}, {"entryPrice": 1e-300}, {"leverage": -1}, {"leverage": 11},
        ):
            with self.subTest(update=update), self.assertRaises(ValidationError):
                PortfolioPosition.model_validate({"instrumentId": A, "quantity": 1, **update})
        with self.assertRaises(ValidationError):
            prediction(baselineClose=1e300)
        with self.assertRaises(ValidationError):
            backtest_direction(overview(A, []), horizon=1, lookback=0)
