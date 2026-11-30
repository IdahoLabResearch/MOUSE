import math
import unittest

from shielding_test_support import load_shielding


class ShieldingExtrapolationTests(unittest.TestCase):
    def setUp(self):
        self.solver, _, _ = load_shielding()

    def point(self, thickness, dose, std=0.0, accepted=True):
        return {'thickness_cm': thickness, 'dose_mrem_per_h': dose,
                'dose_std_dev_mrem_per_h': std, 'dose_quality_accepted': accepted}

    def test_known_exponential_tail_crossing(self):
        result = self.solver._conservative_exponential_tail_extrapolation(
            [self.point(40, 2), self.point(60, 1)], 0.5,
        )
        self.assertAlmostEqual(result['predicted_thickness_cm'], 80)
        self.assertAlmostEqual(result['log_slope_per_cm'], -math.log(2) / 20)

    def test_zero_and_statistically_unresolved_points_are_excluded(self):
        result = self.solver._conservative_exponential_tail_extrapolation([
            self.point(40, 2), self.point(60, 1), self.point(80, 0),
            self.point(90, float('nan')), self.point(100, 0.1, accepted=False),
        ], 0.5)
        self.assertAlmostEqual(result['predicted_thickness_cm'], 80)
        self.assertEqual([p['thickness_cm'] for p in result['points_used']], [40, 60])

    def test_uncertainty_margin_is_applied_before_fit(self):
        result = self.solver._conservative_exponential_tail_extrapolation(
            [self.point(40, 2, 0.2), self.point(60, 1, 0.1)], 0.5,
        )
        expected = 60 + math.log(0.5 / 1.1645) / (-math.log(2) / 20)
        self.assertAlmostEqual(result['predicted_thickness_cm'], expected)
        self.assertGreater(result['predicted_thickness_cm'], 80)

    def test_non_decreasing_duplicate_or_insufficient_tail_is_rejected(self):
        cases = [
            [self.point(40, 1)],
            [self.point(40, 1), self.point(60, 1)],
            [self.point(40, 1), self.point(60, 2)],
            [self.point(40, 2), self.point(40, 1)],
            [self.point(40, 2), self.point(60, 0)],
        ]
        for points in cases:
            with self.subTest(points=points), self.assertRaises(ValueError):
                self.solver._conservative_exponential_tail_extrapolation(points, 0.5)

    def test_direct_pass_requires_interpolation_instead_of_extrapolation(self):
        with self.assertRaisesRegex(ValueError, 'interpolation should be used'):
            self.solver._conservative_exponential_tail_extrapolation(
                [self.point(40, 2), self.point(60, 0.25)], 0.5,
            )

    def test_interpolation_stays_inside_fail_pass_bracket(self):
        predicted = self.solver._exponential_crossing_thickness(
            self.point(40, 1), self.point(80, 0.25), 0.5,
        )
        self.assertAlmostEqual(predicted, 60)

    def test_round_up_does_not_round_valid_grid_value_up_again(self):
        self.assertEqual(self.solver._round_up_to_increment(81.1, 5), 85)
        self.assertEqual(self.solver._round_up_to_increment(80, 5), 80)

    def test_nonfinite_or_invalid_fit_settings_are_rejected(self):
        points = [self.point(40, 2), self.point(60, 1)]
        for target in (0, -1, float('nan'), float('inf')):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.solver._conservative_exponential_tail_extrapolation(points, target)
        for multiplier in (-1, float('nan'), float('inf')):
            with self.subTest(multiplier=multiplier), self.assertRaises(ValueError):
                self.solver._conservative_exponential_tail_extrapolation(points, 0.5, multiplier)
        for increment in (0, -1, float('nan'), float('inf')):
            with self.subTest(increment=increment), self.assertRaises(ValueError):
                self.solver._round_up_to_increment(80, increment)


if __name__ == '__main__':
    unittest.main()
