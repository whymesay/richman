from datetime import date, datetime
from unittest import TestCase

from backend.models import DailyBar, Instrument, Overview, SourceMeta
from backend.research_earnings_study import EarningsSurpriseEvent, earnings_surprise_study


INSTRUMENT = "XNAS:TEST"


def _event(event_id, day, available, **fields):
    return EarningsSurpriseEvent.model_validate({
        "id": event_id, "instrumentId": INSTRUMENT, "reportDate": date(2024, 7, day),
        "actualAvailableAt": available, "actualEps": 1.20, "estimateEps": 1,
        "estimateCapturedAt": "2024-06-28T18:00:00Z", "actualSourceUrl": "https://example.com/earnings",
        "estimateSourceUrl": "https://example.com/consensus", "epsMethod": "adj", "currency": "USD", **fields,
    })


def _overview(prices, *, source="test-source"):
    timestamp = datetime.fromisoformat("2024-07-29T22:00:00Z")
    return Overview(
        instrument=Instrument(id=INSTRUMENT, symbol="TEST", name="Example", mic="XNAS", timezone="America/New_York", currency="USD"),
        bars=[DailyBar(sessionDate=date(2024, 7, day), open=opening, close=closing,
                       low=min(opening, closing), high=max(opening, closing), volume=None)
              for day, opening, closing in prices],
        indicators=[], news=[], evidence=[], snapshotId="0" * 64,
        marketMeta=SourceMeta(source=source, status="fresh", through=timestamp, fetchedAt=timestamp),
        newsMeta=SourceMeta(source="none", status="empty", through=None, fetchedAt=None),
    )


class EarningsSurpriseStudyTest(TestCase):
    def test_fixed_rule_uses_post_observation_open_and_purges_split_overlap(self):
        prices = _overview([(2, 100, 110), (3, 110, 110), (5, 130, 140), (8, 100, 90), (9, 88, 80)])
        events = [
            _event("training", 1, "2024-07-01T20:15:00Z", fiscalYear=2024, fiscalPeriod="Q1",
                   epsMethod="gaap", actualEps=-0.8, estimateEps=-1),
            _event("later-basis", 1, "2024-07-01T20:30:00Z", fiscalYear=2024, fiscalPeriod="Q1"),
            _event("cross", 2, "2024-07-02T21:00:00Z", fiscalYear=2024, fiscalPeriod="Q2"),
            _event("holdout", 5, "2024-07-05T13:30:00Z", fiscalYear=2024, fiscalPeriod="Q3", actualEps=0.9),
            _event("gaap", 5, "2024-07-05T13:30:00Z", fiscalYear=2024, fiscalPeriod="Q3", epsMethod="gaap"),
            _event("repeat", 9, "2024-07-09T12:00:00Z", fiscalYear=2024, fiscalPeriod="q3"),
            _event("demo", 5, "2024-07-05T13:15:00Z", fiscalYear=2024, fiscalPeriod="Q3", demo=True),
        ]
        result = earnings_surprise_study(INSTRUMENT, prices, events, horizon=2, split_date=date(2024, 7, 3),
                                        now=datetime.fromisoformat("2024-07-09T22:00:00Z"), fee_bps_per_side=100)
        self.assertEqual((result.candidateCount, result.training.sampleCount, result.holdout.sampleCount), (3, 1, 1))
        self.assertEqual([(item.eventId, item.reason) for item in result.exclusions], [("cross", "crosses_split")])
        holdout, training = result.samples
        self.assertEqual((training.event.id, training.direction, training.entryDate, training.endDate),
                         ("training", "bullish", date(2024, 7, 2), date(2024, 7, 3)))
        self.assertAlmostEqual(training.surpriseRatio, 0.2)
        self.assertEqual(training.endAt, datetime.fromisoformat("2024-07-03T17:00:00Z"))
        self.assertAlmostEqual(result.training.meanNetDirectionalReturnRatio, 0.079)
        self.assertEqual((holdout.event.id, holdout.direction, holdout.entryDate, holdout.endDate),
                         ("holdout", "bearish", date(2024, 7, 8), date(2024, 7, 9)))
        self.assertAlmostEqual(holdout.feeRatio, 0.018)
        self.assertAlmostEqual(result.holdout.meanNetDirectionalReturnRatio, 0.182)
        self.assertAlmostEqual(result.holdout.meanNetLongReturnRatio, -0.218)
        self.assertAlmostEqual(result.holdout.meanExcessReturnRatio, 0.4)
        filtered = earnings_surprise_study(INSTRUMENT, prices, events, horizon=2, split_date=date(2024, 7, 3),
                                          now=datetime.fromisoformat("2024-07-09T22:00:00Z"), start=date(2024, 7, 9))
        self.assertEqual(filtered.candidateCount, 0)

    def test_rejects_missing_late_zero_consensus_and_unfinished_session(self):
        prices = _overview([(25, 100, 100), (26, 110, 100), (29, 100, 90)])
        events = [
            _event("missing", 22, "2024-07-22T20:30:00Z", estimateCapturedAt=None),
            _event("late", 23, "2024-07-24T00:05:00Z", estimateCapturedAt="2024-07-23T23:59:00Z"),
            _event("zero", 24, "2024-07-24T20:00:00Z", estimateEps=0),
            _event("same", 25, "2024-07-25T12:00:00Z", actualEps=1),
            _event("delayed", 26, "2024-07-29T15:00:00Z"),
            _event("pending", 29, "2024-07-29T21:00:00Z"),
        ]
        result = earnings_surprise_study(INSTRUMENT, prices, events, horizon=1, split_date=date(2024, 7, 1),
                                        now=datetime.fromisoformat("2024-07-29T17:00:00Z"))
        self.assertEqual(result.samples, [])
        self.assertEqual((result.candidateCount, result.lastSessionDate), (6, date(2024, 7, 26)))
        self.assertIsNone(result.holdout.hitRate)
        self.assertEqual({item.eventId: item.reason for item in result.exclusions}, {
            "missing": "missing_estimate", "late": "late_estimate", "zero": "zero_estimate", "same": "no_surprise",
            "delayed": "missing_sessions", "pending": "pending_actual",
        })
        delayed = next(item for item in result.exclusions if item.eventId == "delayed")
        self.assertEqual(delayed.missingSessions, [date(2024, 7, 30)])

    def test_requires_every_session_and_can_report_without_prices(self):
        prices = _overview([(23, 100, 100), (25, 110, 100)])
        event = _event("gap", 22, "2024-07-22T20:30:00Z")
        parameters = {"horizon": 3, "split_date": date(2024, 7, 1), "now": datetime.fromisoformat("2024-07-25T22:00:00Z")}
        gaps = earnings_surprise_study(INSTRUMENT, prices, [event], **parameters)
        missing = earnings_surprise_study(INSTRUMENT, None, [event], **parameters)
        demo = earnings_surprise_study(INSTRUMENT, prices, [event, event.model_copy(update={"demo": True})], demo=True, **parameters)
        self.assertEqual(gaps.exclusions[0].missingSessions, [date(2024, 7, 24)])
        self.assertEqual(missing.exclusions[0].missingSessions, [date(2024, 7, day) for day in range(23, 26)])
        self.assertIsNone(missing.source)
        self.assertEqual(demo, missing)
