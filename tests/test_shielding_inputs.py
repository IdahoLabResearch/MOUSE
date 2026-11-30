import unittest
import warnings

from core_design.shielding_inputs import (
    DYNAMIC_SHIELDING,
    OUTER_THICKNESS,
    validate_dynamic_shielding_inputs,
    validate_resolved_shielding_thickness,
    validate_shielding_inputs,
)


class ShieldingInputTests(unittest.TestCase):
    def test_dynamic_mode_rejects_any_supplied_thickness(self):
        for value in (20.0, 0, -1, None, 'invalid', float('nan')):
            with self.subTest(value=value):
                with self.assertRaisesRegex(
                    ValueError, 'Remove this thickness input so MOUSE can estimate it'
                ):
                    validate_shielding_inputs({DYNAMIC_SHIELDING: True, OUTER_THICKNESS: value})

    def test_dynamic_mode_needs_no_placeholder_and_does_not_mutate_inputs(self):
        params = {DYNAMIC_SHIELDING: True, 'Shielding Initial Upper Thickness': 60.0}
        before = params.copy()
        validate_shielding_inputs(params)
        self.assertEqual(params, before)

    def test_fixed_mode_is_default_and_accepts_positive_thickness(self):
        for mode in ({}, {DYNAMIC_SHIELDING: False}):
            params = dict(mode, **{OUTER_THICKNESS: 39.37})
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                validate_shielding_inputs(params)
            self.assertEqual(caught, [])
            self.assertEqual(validate_resolved_shielding_thickness(params), 39.37)

    def test_missing_fixed_thickness_explains_how_to_fix_input(self):
        for params in ({}, {DYNAMIC_SHIELDING: False}):
            with self.subTest(params=params):
                with self.assertRaisesRegex(
                    ValueError, 'Supply a thickness or enable'
                ):
                    validate_shielding_inputs(params)

    def test_zero_fixed_thickness_is_accepted_with_clear_warning(self):
        with self.assertWarnsRegex(
            UserWarning, '0 cm. No out-of-vessel shielding is included in the mass and cost'
        ):
            validate_shielding_inputs({OUTER_THICKNESS: 0})

    def test_invalid_fixed_thickness_is_rejected(self):
        for value in (-0.1, float('nan'), float('inf'), -float('inf'), None,
                      'invalid', [], True, False, complex(1, 1)):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, 'finite, nonnegative number in cm'):
                    validate_shielding_inputs({OUTER_THICKNESS: value})

    def test_dynamic_switch_requires_boolean_to_avoid_string_truthiness(self):
        for value in ('False', 'True', None, 0, 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, 'must be True or False'):
                    validate_dynamic_shielding_inputs({DYNAMIC_SHIELDING: value})

    def test_early_check_allows_legacy_fixed_inputs_to_be_declared_later(self):
        for params in ({}, {DYNAMIC_SHIELDING: False}):
            self.assertFalse(validate_dynamic_shielding_inputs(params))

    def test_resolved_dynamic_output_is_accepted_without_input_conflict(self):
        params = {DYNAMIC_SHIELDING: True, OUTER_THICKNESS: 60.0}
        self.assertEqual(validate_resolved_shielding_thickness(params), 60.0)

    def test_zero_dynamic_result_also_warns(self):
        with self.assertWarnsRegex(UserWarning, '0 cm'):
            thickness = validate_resolved_shielding_thickness(
                {DYNAMIC_SHIELDING: True, OUTER_THICKNESS: 0.0}
            )
        self.assertEqual(thickness, 0.0)

    def test_missing_dynamic_result_requires_estimation_before_mass(self):
        with self.assertRaisesRegex(ValueError, 'Complete dynamic shielding estimation'):
            validate_resolved_shielding_thickness({DYNAMIC_SHIELDING: True})


if __name__ == '__main__':
    unittest.main()
