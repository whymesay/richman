"""Point-in-time ordering and raw-score loss are separate from binary trading accuracy."""

from unittest import TestCase

from scripts.equity_oos.score_quality import aggregate, blocks, concordance, daily, interval


def example(cik, fall, score, original):
    return dict(cik=cik, signal="2023-03-31", move=fall, score=score, original=original)


class QualityTests(TestCase):
    def test_high_score_means_down_and_ties_split(self):
        self.assertEqual(concordance([0.6, 0.4], [True, False]), 1)
        self.assertEqual(concordance([0.1, 0.8], [True, False]), 0)
        self.assertEqual(concordance([0.8, 0.8, 0.6], [True, False, False]), .75)
        self.assertEqual(concordance([.4] * 3, [False, True, True]), .5)
        self.assertIsNone(concordance([.8, .4], [True, True]))
        with self.assertRaises(ValueError):
            concordance([.1, float("nan")], [True, False])

    def test_same_day_includes_neutrals_and_flat_is_not_down(self):
        a = daily([example("1", -1, .6, "neutral"), example("2", 0, .4, "neutral")], .5)
        self.assertEqual(a["auc"], 1)
        self.assertEqual(a["coarse"], .5)
        self.assertEqual(a["down"], .5)
        self.assertAlmostEqual(a["brier"], .16)
        self.assertAlmostEqual(a["loss"], -.09)
        with self.assertRaisesRegex(ValueError, "invalid_cross_section"):
            daily([example("1", -1, .6, "neutral"), example("1", 1, .4, "bullish")], .5)

    def test_dates_weighted_equally_even_with_different_universe_sizes(self):
        first = daily([example("1", -1, .6, "bullish"), example("2", 1, .4, "bullish")], .5)
        second = daily([example(str(i), i - 8, .2 if i < 8 else .6, "neutral") for i in range(10)], .5)
        none = daily([example("1", -1, .3, "neutral")], .5)
        result = aggregate([first, second, none], False)
        self.assertEqual(result["defined"], 2)
        self.assertEqual(result["auc"], .5)
        self.assertAlmostEqual(result["down"], (.5 + .8 + 1) / 3)

    def test_resampling_is_deterministic_and_preserves_adjacent_dates(self):
        draws = list(blocks(62, times=12))
        self.assertEqual(draws, list(blocks(62, times=12)))
        for draw in draws:
            self.assertEqual(len(draw), 62)
            for i in range(1, len(draw)):
                if i % 3:
                    self.assertEqual(draw[i], (draw[i - 1] + 1) % 62)
        self.assertEqual(interval(list(range(41))), [1, 39])
