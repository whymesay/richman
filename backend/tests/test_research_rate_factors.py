from datetime import date, timedelta
from itertools import accumulate
from random import Random
from unittest import TestCase

from backend.research_rate_factors import rate_checkpoints, rate_factors
from backend.research_real_rates import RealRatePair


def series(x, z):
    dates = [date(2026, 1, 2) + timedelta(days=i) for i in range(len(x) + 1)]
    history = [RealRatePair(sessionDate=day, realPct=a / 100, compensationPct=b / 100,
                            nominalPct=(a + b) / 100, connected=i > 0)
               for i, (day, a, b) in enumerate(zip(dates, accumulate(x, initial=200), accumulate(z, initial=210)))]
    return history, dates, [.001 - a * .0003 + b * .0007 for a, b in zip(x, z)]


class RateFactorsTest(TestCase):
    def test_expanding_fits_use_only_returns_ending_at_or_before_each_base(self):
        x = [1, -2, 3, 4] * 25
        z = [-2, 7, 2, 9] * 25
        h, dates, returns = series(x, z)
        points = rate_checkpoints(h, dates, returns)
        self.assertEqual(len(points), 101)
        for n, row in enumerate(points):
            self.assertEqual((row.sessionDate, row.paired), (dates[n], n))
            if n < 20:
                self.assertEqual(row.issue, "short_history")
                self.assertIsNone(row.fit)
                continue
            self.assertIsNone(row.issue)
            self.assertEqual((row.fit.start, row.fit.through), (dates[0], dates[n]))
            self.assertAlmostEqual(row.fit.interceptPp, .1)
            self.assertAlmostEqual(row.fit.realPer10Bp, -.3)
            self.assertAlmostEqual(row.fit.compensationPer10Bp, .7)
            self.assertAlmostEqual(row.fit.rSquared, 1.)
            self.assertEqual(row.fit.realRangeBp, (-2, 4))
            self.assertEqual(row.fit.compensationRangeBp, (-2, 9))
        altered = rate_checkpoints(h, dates, returns[:50] + [1.] * 50)
        self.assertEqual(altered[:51], points[:51])
        self.assertNotEqual(altered[51], points[51])

    def test_each_checkpoint_agrees_with_a_full_refit_including_after_gaps(self):
        random = Random(15)
        h, dates, _ = series([random.randint(-7, 12) for _ in range(85)],
                             [random.randint(-9, 11) for _ in range(85)])
        changes = [random.gauss(.0001, .01) for _ in range(85)]
        del h[42]
        for point in rate_checkpoints(h, dates, changes):
            n = dates.index(point.sessionDate)
            ref = rate_factors(h, dates[:n+1], changes[:n])
            self.assertEqual((point.paired, point.issue), (ref.paired, ref.issue))
            if not ref.issue:
                self.assertEqual((point.fit.start, point.fit.through), (ref.start, ref.end))
                self.assertAlmostEqual(point.fit.realPer10Bp, ref.real.per10Bp)
                self.assertAlmostEqual(point.fit.compensationPer10Bp, ref.compensation.per10Bp)
                self.assertAlmostEqual(point.fit.rSquared, ref.rSquared)
        flat = rate_checkpoints(h, dates, [0.] * 85)[-1]
        self.assertEqual((flat.fit, flat.issue), (None, "flat"))
        singular = rate_checkpoints(*series([1, 2] * 15, [2, 4] * 15))[-1]
        self.assertEqual((singular.fit, singular.issue), (None, "collinear"))

    def test_recovers_slopes_at_nonzero_intercept_and_keeps_units(self):
        x, z = [1, -2, 3, 4] * 6, [-2, 7, 2, 9] * 6
        result = rate_factors(*series(x, z))
        self.assertEqual(result.paired, 24)
        self.assertIsNone(result.issue)
        self.assertAlmostEqual(result.real.per10Bp, -.3)
        self.assertAlmostEqual(result.compensation.per10Bp, .7)
        self.assertAlmostEqual(result.rSquared, 1)
        self.assertAlmostEqual(result.real.omitOneMin, -.3)
        self.assertAlmostEqual(result.compensation.omitOneMax, .7)

    def test_missing_endpoint_removes_two_intervals_and_no_range_at_minimum(self):
        h, dates, changes = series([1, -2] * 11, [-2, 7, 2, 9, 5, 3, 6, 9, 8, 2, 5] * 2)
        result = rate_factors(h[:10] + h[11:], dates, changes)
        self.assertEqual(result.paired, 20)
        self.assertAlmostEqual(result.real.per10Bp, -.3)
        self.assertIsNone(result.real.omitOneMax)
        self.assertEqual(rate_factors(h[3:], dates, changes).issue, 'short_history')
        with self.assertRaises(ValueError):
            rate_factors(h, dates[::-1], changes)

    def test_singular_flat_and_unstable_subsets_do_not_get_a_range(self):
        x = [1, -2] * 12
        h, days, changes = series(x, [1, 2, 3] * 8)
        self.assertEqual(rate_factors(h, days, [0.] * 24).issue, 'flat')
        self.assertEqual(rate_factors(*series(x, [1] * 24)).issue, 'flat')
        self.assertEqual(rate_factors(*series(x, [-a for a in x])).issue, 'collinear')
        self.assertEqual(rate_factors(*series(x, x[:-1] + [-1.9])).issue, 'collinear')
        outcome = rate_factors(*series(x, x[:-1] + [15]))
        self.assertIsNone(outcome.issue)
        self.assertIsNone(outcome.real.omitOneMin)
        self.assertIsNone(outcome.compensation.omitOneMax)

    def test_leave_one_out_bounds_equal_direct_refits(self):
        random = Random(42)
        x = [random.randint(-8, 8) for _ in range(60)]
        z = [random.randint(-5, 9) for _ in range(60)]
        changes = [random.gauss(0, .01) for _ in range(60)]
        history, days, _ = series(x, z)
        result = rate_factors(history, days, changes)
        bounds = []
        for i in range(60):
            h, days, _ = series(x[:i] + x[i+1:], z[:i] + z[i+1:])
            fitted = rate_factors(h, days, changes[:i] + changes[i+1:])
            bounds.append((fitted.real.per10Bp, fitted.compensation.per10Bp))
        for slope, values in zip((result.real, result.compensation), zip(*bounds)):
            self.assertAlmostEqual(slope.omitOneMin, min(values))
            self.assertAlmostEqual(slope.omitOneMax, max(values))
