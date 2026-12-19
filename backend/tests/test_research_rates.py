from datetime import UTC, date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from backend.research_public import cached_feed, refresh_feed, treasury_curve
from backend.research_rates import TreasuryDay, rate_exposure
from backend.research_store import ResearchStore


def rates(moves):
    total = 0
    history = []
    for i, move in enumerate([0, *moves]):
        total += move
        history.append(TreasuryDay(sessionDate=date(2026, 1, 2) + timedelta(days=i), twoYearPct=4,
                                   tenYearPct=4.12 + total / 100))
    return history


def xml(year, dates):
    entries = [f"""<entry><content><properties xmlns="urn:test">
      <NEW_DATE>{year}-{day}</NEW_DATE><BC_3MONTH>4.5</BC_3MONTH>
      <BC_2YEAR>4</BC_2YEAR><BC_5YEAR>4.1</BC_5YEAR>
      <BC_10YEAR>4.12</BC_10YEAR><BC_30YEAR>5</BC_30YEAR>
      </properties></content></entry>""" for day in dates]
    return ('<feed xmlns="urn:atom"><title>DailyTreasuryYieldCurveRateData</title>'
            + ''.join(entries) + '</feed>').encode()


class RatesTest(TestCase):
    def test_units_intercept_and_largest_move_direction(self):
        moves = [1, -3, 2, -1, -2] * 4 + [10, -12]
        history = rates(moves)
        returns = [.003 - move * .0004 for move in moves]
        result = rate_exposure(history, [p.sessionDate for p in history], returns)
        self.assertAlmostEqual(result.correlation, -1)
        self.assertAlmostEqual(result.slopePpPer10Bp, -.4)
        self.assertEqual(result.paired, len(moves))
        self.assertEqual([p.moveBp for p in result.largestMoves], [-12, 10, -3, -3, -3])
        self.assertAlmostEqual(result.largestMoves[0].groupReturnPct, .78)
        self.assertEqual(result.largestMoves[0].end, history[-1].sessionDate)

    def test_both_endpoints_required_and_small_or_flat_samples_suppressed(self):
        history = rates([-1, 3] * 10)
        dates = [p.sessionDate for p in history]
        returns = [0.01, -0.02] * 10
        self.assertIsNotNone(rate_exposure(history, dates, returns).correlation)
        gap = rate_exposure(history[:5] + history[6:], dates, returns)
        self.assertEqual(gap.paired, 18)
        self.assertIsNone(gap.correlation)
        self.assertIsNone(gap.slopePpPer10Bp)
        self.assertTrue(all(dates[5] not in (p.start, p.end) for p in gap.largestMoves))
        self.assertIsNone(rate_exposure(history, dates, [0] * 20).correlation)
        self.assertIsNone(rate_exposure(rates([1] * 20), dates, returns).slopePpPer10Bp)
        with self.assertRaises(ValueError):
            rate_exposure(history + [history[0]], dates, returns)

    def test_rollover_holds_prior_year_but_removes_withdrawn_rows(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        start = datetime(2026, 12, 31, 12, tzinfo=UTC)
        batches = [treasury_curve(xml(2026, ["12-29", "12-30"]), date(2026, 12, 31)),
                   treasury_curve(xml(2027, ["01-04", "01-05"]), date(2027, 1, 5)),
                   treasury_curve(xml(2027, ["01-05", "01-06"]), date(2027, 1, 6))]
        with patch("backend.research_public.fetch_public", side_effect=batches):
            for i in (0, 6, 7):
                refresh_feed(store, "treasury", start + timedelta(days=i))
        feed = cached_feed(store, "treasury")
        self.assertEqual([r.sessionDate.isoformat() for r in feed.batch.rates],
                         ["2026-12-29", "2026-12-30", "2027-01-05", "2027-01-06"])
        self.assertTrue(all(f.date == date(2027, 1, 6) for f in feed.batch.facts))
        self.assertTrue(all(f.start is None for f in feed.batch.facts))
