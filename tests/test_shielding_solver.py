from contextlib import ExitStack, redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shielding_test_support import load_shielding


class ShieldingSolverTests(unittest.TestCase):
    def setUp(self):
        self.solver, _, self.openmc = load_shielding()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(redirect_stderr(StringIO()))
        self.prepare = self.stack.enter_context(patch.object(self.solver, 'prepare_shielding_geometry'))
        core = {'source_rate_n_per_s': 1e12, 'radial_leakage_fraction_per_source': 0.1,
                'axial_non_leakage_probability': 0.9, 'total_leakage_fraction_per_source': 0.19}
        self.extract = self.stack.enter_context(
            patch.object(self.solver, 'extract_bol_core_leakage', return_value=core))
        self.transfer = self.stack.enter_context(patch.object(
            self.solver, 'transport_source_to_intake_vessel', return_value={'source_rate_n_per_s': 1e10}))
        self.evaluate = self.stack.enter_context(patch.object(self.solver, 'evaluate_shielding_candidate'))
        self.params = {
            'Dynamic Shielding Calculation': True,
            'Shielding Working Directory': str(self.root),
            'Shielding Initial Upper Thickness': 40.0,
            'Shielding Thickness Growth Factor': 1.5,
            'Shielding Maximum Search Iterations': 0,
            'Shielding Maximum Thickness': 200.0,
            'Shielding Dose Limit': 0.5,
        }

    def result(self, thickness, dose, std=0.0, usable=True):
        return {'thickness_cm': thickness, 'dose_mrem_per_h': dose,
                'dose_std_dev_mrem_per_h': std, 'dose_relative_error': std / dose if dose > 0 else float('inf'),
                'dose_quality_accepted': usable, 'dose_resolved': usable,
                'decay_photon_rate_per_s': 1e6}

    def run_solver(self):
        return self.solver.estimate_dynamic_shielding(self.params, self.root / 'statepoint.100.h5')

    def test_direct_solution_without_placeholder_is_recorded(self):
        self.evaluate.side_effect = lambda p, s, t, d: self.result(t, 2 ** ((60 - t) / 20) * 0.5)
        summary = self.run_solver()
        self.assertEqual(self.params['Out Of Vessel Shield Thickness'], 60)
        self.assertTrue(self.params['Shielding Dose Criterion Met'])
        self.assertFalse(self.params['Shielding Thickness Extrapolated'])
        saved = json.loads((Path(self.params['Shielding Calculation Directory']) / 'shielding_summary.json').read_text())
        self.assertEqual(saved['selected'], summary['selected'])

    def test_failed_confirmation_retains_already_passing_upper_point(self):
        # 40 cm fails; 60 cm passes; the fitted 50 cm confirmation fails.
        doses = {40: 1.0, 60: 0.25, 50: 0.6}
        self.evaluate.side_effect = lambda p, s, t, d: self.result(t, doses[t])
        summary = self.run_solver()
        self.assertTrue(summary['search_diagnostics']['confirmation_performed'])
        self.assertEqual(self.params['Out Of Vessel Shield Thickness'], 60)
        self.assertTrue(self.params['Shielding Dose Criterion Met'])

    def test_unresolved_minimum_does_not_discard_known_direct_pass(self):
        self.evaluate.side_effect = lambda p, s, t, d: self.result(t, 0.25 if t else 0, usable=t > 0)
        self.run_solver()
        self.assertEqual(self.params['Out Of Vessel Shield Thickness'], 40)
        self.assertTrue(self.params['Shielding Dose Criterion Met'])
        self.assertFalse(self.params['Shielding Thickness Extrapolated'])

    def test_direct_zero_solution_is_accepted_with_warning(self):
        self.evaluate.side_effect = lambda p, s, t, d: self.result(t, 0.25)
        with self.assertWarnsRegex(UserWarning, '0 cm'):
            self.run_solver()
        self.assertEqual(self.params['Out Of Vessel Shield Thickness'], 0)
        self.assertTrue(self.params['Shielding Dose Criterion Met'])

    def test_unresolved_tail_allows_flagged_rounded_extrapolation(self):
        def candidate(p, source, thickness, directory):
            return self.result(thickness, {40: 2, 60: 1}.get(thickness, 0), usable=thickness < 90)
        self.evaluate.side_effect = candidate
        summary = self.run_solver()
        self.assertEqual(self.params['Out Of Vessel Shield Thickness'], 80)
        self.assertFalse(self.params['Shielding Dose Criterion Met'])
        self.assertTrue(self.params['Shielding Dose Criterion Estimated Met'])
        self.assertTrue(self.params['Shielding Thickness Extrapolated'])
        self.assertTrue(summary['selected']['dose_estimated'])
        tail = summary['evaluations'][-1]
        self.assertEqual(tail['full_candidate_retry_count'], 1)
        self.assertEqual(tail['activation_particles_per_batch'], 20000)
        self.assertEqual(tail['initial_photon_particles_per_batch'], 200000)

    def test_high_uncertainty_candidate_is_retried_at_higher_statistics(self):
        def candidate(p, source, thickness, directory):
            if thickness == 40 and p['Shielding Particles'] == 5000:
                return self.result(thickness, 1, std=0.8, usable=False)
            return self.result(thickness, 1 if thickness < 60 else 0.5)
        self.evaluate.side_effect = candidate
        summary = self.run_solver()
        point = summary['evaluations'][0]
        self.assertEqual(point['full_candidate_retry_count'], 1)
        self.assertEqual(len(point['statistical_attempts']), 2)
        self.assertTrue(self.params['Shielding Dose Criterion Met'])

    def test_above_maximum_extrapolation_fails_without_publishing_thickness(self):
        self.params['Shielding Maximum Thickness'] = 90
        def candidate(p, source, thickness, directory):
            return self.result(thickness, {40: 4, 60: 2}.get(thickness, 0), usable=thickness < 90)
        self.evaluate.side_effect = candidate
        with self.assertRaisesRegex(RuntimeError, 'above the configured maximum'):
            self.run_solver()
        self.assertNotIn('Out Of Vessel Shield Thickness', self.params)
        failure = json.loads(next(self.root.glob('run_*/shielding_failure.json')).read_text())
        self.assertEqual(failure['maximum_thickness_cm'], 90)
        self.assertFalse(list(self.root.glob('run_*/shielding_summary.json')))

    def test_insufficient_positive_points_fail_instead_of_accepting_zero(self):
        self.evaluate.side_effect = lambda p, s, t, d: self.result(t, 0, usable=False)
        with self.assertRaisesRegex(RuntimeError, 'At least two resolved positive-dose points'):
            self.run_solver()
        self.assertNotIn('Out Of Vessel Shield Thickness', self.params)

    def test_conflicting_input_fails_before_transport_or_output_creation(self):
        self.params['Out Of Vessel Shield Thickness'] = 0
        with self.assertRaisesRegex(ValueError, 'Remove this thickness input'):
            self.run_solver()
        self.prepare.assert_not_called()
        self.extract.assert_not_called()
        self.evaluate.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_fixed_mode_cannot_invoke_estimator(self):
        self.params['Dynamic Shielding Calculation'] = False
        with self.assertRaisesRegex(ValueError, 'Enable'):
            self.run_solver()
        self.prepare.assert_not_called()

    def test_invalid_search_settings_fail_before_transport(self):
        for key, value in (('Shielding Dose Limit', float('nan')),
                           ('Shielding Initial Upper Thickness', float('nan')),
                           ('Shielding Minimum Thickness', -1),
                           ('Shielding Maximum Thickness', 20),
                           ('Shielding Thickness Tolerance', 0)):
            with self.subTest(key=key):
                params = dict(self.params, **{key: value})
                with self.assertRaises(ValueError):
                    self.solver.estimate_dynamic_shielding(params, 'statepoint.h5')
        self.prepare.assert_not_called()
        self.extract.assert_not_called()

    def test_global_config_is_restored_and_data_paths_resolved_on_success_and_failure(self):
        for fail in (False, True):
            for initial in ({}, {'chain_file': 'original.xml', 'cross_sections': 'original-xs.xml'}):
                with self.subTest(fail=fail, initial=initial):
                    self.openmc.config = initial.copy()
                    params = dict(self.params, cross_sections_xml_location='xs.xml', simplified_chain_thermal_xml='chain.xml')
                    def implementation(target, statepoint):
                        self.assertTrue(Path(target['cross_sections_xml_location']).is_absolute())
                        self.assertTrue(Path(target['simplified_chain_thermal_xml']).is_absolute())
                        self.assertTrue(statepoint.is_absolute())
                        self.openmc.config['chain_file'] = 'shield-chain.xml'
                        self.openmc.config['cross_sections'] = 'shield-xs.xml'
                        target['Out Of Vessel Shield Thickness'] = 50
                        if fail:
                            raise RuntimeError('transport failed')
                        return {'selected': {'thickness_cm': 50}}
                    with patch.object(self.solver, '_estimate_dynamic_shielding', side_effect=implementation):
                        if fail:
                            with self.assertRaisesRegex(RuntimeError, 'transport failed'):
                                self.solver.estimate_dynamic_shielding(params, 'statepoint.h5')
                            self.assertNotIn('Out Of Vessel Shield Thickness', params)
                        else:
                            self.solver.estimate_dynamic_shielding(params, 'statepoint.h5')
                            self.assertEqual(params['Out Of Vessel Shield Thickness'], 50)
                    self.assertEqual(params['cross_sections_xml_location'], 'xs.xml')
                    self.assertEqual(self.openmc.config, initial)

    def test_working_directory_is_restored_after_transport_error(self):
        original = Path.cwd()
        with self.assertRaisesRegex(RuntimeError, 'failed'):
            with self.solver._working_directory(self.root / 'candidate'):
                raise RuntimeError('failed')
        self.assertEqual(Path.cwd(), original)

    def test_repeated_runs_have_unique_directories(self):
        first = self.solver._create_unique_run_directory(self.root)
        second = self.solver._create_unique_run_directory(self.root)
        self.assertNotEqual(first, second)

    def test_activation_schedule_retains_constant_source_and_decay(self):
        steps, rates = self.solver._activation_schedule({})
        self.assertEqual(steps, [60 * 365.25, 90])
        self.assertEqual(rates, [1, 0])
        self.assertEqual(self.solver._activation_schedule({'Shielding Decay Days': 0})[1], [1])

    def test_leakage_is_power_normalized_with_axial_correction(self):
        # Use the real extraction function, replacing only statepoint data and
        # the existing axial correction routine.
        solver, _, openmc = load_shielding()
        statepoint = openmc.StatePoint.return_value.__enter__.return_value
        def tally(name):
            if name == 'boc_total_kappa_fission':
                return SimpleNamespace(mean=[1e8])
            return SimpleNamespace(mean=[0.01] * 11, std_dev=[0.001] * 11)
        statepoint.get_tally.side_effect = tally
        solver.corrected_keff_static.return_value = {
            'axial_non_leakage_probability': 0.5,
            'total_non_leakage_probability': 0.4,
        }
        params = {'Power MWt': 1, 'Active Height': 100,
                  'Axial Reflector Thickness': 10, 'Core Radius': 50}
        result = solver.extract_bol_core_leakage(params, 'unused.h5')
        expected_fraction = 1 - (1 - 0.11) * 0.5
        self.assertAlmostEqual(result['total_leakage_fraction_per_source'], expected_fraction)
        self.assertAlmostEqual(result['source_rate_n_per_s'], 1e6 / (1e8 * solver.ELECTRON_VOLT_J) * expected_fraction)
        self.assertAlmostEqual(sum(result['probabilities']), 1)


if __name__ == '__main__':
    unittest.main()
