"""Exercise lifetime handling at real workflow boundaries without transport runs."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from core_design.fuel_lifetime import (
    EXTRAPOLATED,
    INTERPOLATED,
    LOWER_BOUND,
    SUBCRITICAL,
    InvalidFuelLifetimeError,
    estimate_fuel_lifetime,
    record_fuel_lifetime,
)


# Import the production module using the same dependency boundary as the app.
# The tests patch its OpenMC/WATTS objects individually, whether it was already
# imported by another regression module or first imported here.
_openmc = MagicMock()
_mpl = MagicMock()
with patch.dict(sys.modules, {
    'openmc': _openmc,
    'openmc.deplete': _openmc.deplete,
    'openmc.mgxs': _openmc.mgxs,
    'watts': MagicMock(),
    'matplotlib': _mpl,
    'matplotlib.pyplot': _mpl.pyplot,
    'matplotlib.patches': _mpl.patches,
}):
    from core_design import utils


class FuelLifetimeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.output = StringIO()
        self.stack.enter_context(redirect_stdout(self.output))
        self.stack.enter_context(redirect_stderr(StringIO()))
        self.openmc = MagicMock()
        self.openmc.config = {}
        self.watts = MagicMock()
        self.stack.enter_context(patch.object(utils, 'openmc', self.openmc))
        self.stack.enter_context(patch.object(utils, 'watts', self.watts))

    def params(self, shutdown=False):
        return {
            'cross_sections_xml_location': 'cross_sections.xml',
            'simplified_chain_thermal_xml': 'chain.xml',
            'Power MWt': 15.0,
            'Time Steps': [86400.0, 86400.0],
            'Active Height': 100.0,
            'Axial Reflector Thickness': 20.0,
            'Core Radius': 50.0,
            'Common Temperature': 900.0,
            'Cold Shutdown Temperature': 300.0,
            'Shutdown Margin Calc': shutdown,
            'Isothermal Temperature Coefficients': False,
        }

    def record(self, params, times, keff):
        record_fuel_lifetime(params, estimate_fuel_lifetime(times, keff))

    def dynamic_params(self, reactor_type='LTMR'):
        params = self.params(shutdown=True)
        params.update({
            'reactor type': reactor_type,
            'Dynamic Shielding Calculation': True,
            'Isothermal Temperature Coefficients': True,
            'Temperature Perturbation': 100,
            'In Vessel Shield Thickness': 10 if reactor_type == 'LTMR' else 0,
            'In Vessel Shield Material': 'B4C_natural',
            'Out Of Vessel Shield Material': 'WEP',
            'Out Of Vessel Shield Effective Density Factor': 0.5,
            'Vessel Thickness': 2,
            'Vessel Lower Plenum Height': 5,
            'Vessel Upper Plenum Height': 6,
            'Vessel Upper Gas Gap': 7,
            'Vessel Bottom Depth': 8,
            'Vessel Material': 'SA508',
            'Gap Between Vessel And Guard Vessel': 3,
            'Guard Vessel Thickness': 4,
            'Guard Vessel Material': 'stainless_steel',
            'Gap Between Guard Vessel And Cooling Vessel': 5,
            'Cooling Vessel Thickness': 6,
            'Cooling Vessel Material': 'stainless_steel',
            'Gap Between Cooling Vessel And Intake Vessel': 7,
            'Intake Vessel Thickness': 8,
            'Intake Vessel Material': 'stainless_steel',
        })
        return params

    def test_dynamic_workflow_runs_once_before_depletion_for_all_reactors(self):
        from reactor_engineering_evaluation.tools import calculate_shielding_masses
        from reactor_engineering_evaluation.vessels_calcs import vessels_specs
        for reactor in ('LTMR', 'GCMR', 'HPMR'):
            with self.subTest(reactor=reactor), TemporaryDirectory() as directory:
                params = self.dynamic_params(reactor)
                events = []
                original_directory = Path.cwd()
                caller = Path(directory).resolve()
                params['Shielding Working Directory'] = 'shielding_outputs'
                def estimate(target, statepoint):
                    events.append('shielding')
                    self.assertEqual(statepoint, 'operating-bol.h5')
                    self.assertTrue(Path(target['cross_sections_xml_location']).is_absolute())
                    self.assertTrue(Path(target['simplified_chain_thermal_xml']).is_absolute())
                    self.assertNotIn('Out Of Vessel Shield Thickness', target)
                    output = Path(target['Shielding Working Directory'])
                    self.assertFalse(output.is_relative_to(Path.cwd()))
                    output.mkdir()
                    (output / 'result.json').write_text('{}')
                    target['Out Of Vessel Shield Thickness'] = 60
                    target['In Vessel Shield Inner Radius'] = target['Core Radius']
                    target['In Vessel Shield Outer Radius'] = target['Core Radius'] + target['In Vessel Shield Thickness']
                    target['Vessel Radius'] = target['In Vessel Shield Outer Radius']
                    vessels_specs(target)
                estimator = MagicMock(side_effect=estimate)
                def depletion(target, geometry, settings):
                    events.append('depletion')
                    self.assertEqual(target['Out Of Vessel Shield Thickness'], 60)
                    self.record(target, [0, 100, 200], [1.04, 1.02, 0.98])
                    target.update({
                        'keff 2D': [1.04, 1.02, 0.98], 'keff 2D Uncertainty': [0.001] * 3,
                        'keff 3D (2D corrected)': [1.04, 1.02, 0.98],
                        'keff 3D (2D corrected) Uncertainty': [0.001] * 3,
                    })
                    return 150, 1000, 9000, None
                def snapshots(builder, target):
                    events.append('snapshots')
                    # Exercise the real snapshot boundary: it runs OpenMC but
                    # must never invoke shielding again or reject solver output.
                    utils._run_static_snapshot(builder, target, 'snapshot.xml', 1000, False)
                def plugin(target, function):
                    self.assertFalse(target['Shutdown Margin Calc'])
                    events.append('build-operating')
                    plugin_parent = Path.cwd()
                    with TemporaryDirectory(dir=caller) as work:
                        try:
                            os.chdir(work)
                            return function()
                        finally:
                            os.chdir(plugin_parent)
                self.watts.PluginOpenMC.return_value.side_effect = plugin
                self.openmc.run.side_effect = lambda: events.append('openmc')
                with patch.dict(sys.modules, {'core_design.shielding': SimpleNamespace(estimate_dynamic_shielding=estimator)}), \
                     patch.object(utils, 'openmc_depletion', side_effect=depletion), \
                     patch.object(utils, '_latest_statepoint_file', side_effect=['operating-bol.h5', 'lifecycle.h5']), \
                     patch.object(utils, '_run_lifecycle_snapshot_calculations', side_effect=snapshots):
                    try:
                        os.chdir(caller)
                        utils.run_openmc(MagicMock(), MagicMock(), params)
                    finally:
                        os.chdir(original_directory)
                estimator.assert_called_once_with(params, 'operating-bol.h5')
                self.assertEqual(events, ['build-operating', 'openmc', 'shielding', 'depletion', 'snapshots', 'openmc'])
                self.assertTrue((caller / 'shielding_outputs' / 'result.json').is_file())
                self.assertEqual(Path(params['Shielding Working Directory']), caller / 'shielding_outputs')
                self.assertTrue(params['Shutdown Margin Calc'])
                self.assertTrue(params['Isothermal Temperature Coefficients'])
                self.assertEqual(params['Common Temperature'], 900)
                self.assertEqual(params['Uranium Mass'], 10)
                calculate_shielding_masses(params)
                fixed = dict(params, **{'Dynamic Shielding Calculation': False})
                calculate_shielding_masses(fixed)
                self.assertEqual(params['Out Of Vessel Shield Mass'], fixed['Out Of Vessel Shield Mass'])

    def test_shielding_failure_stops_before_depletion_and_restores_user_flags(self):
        params = self.dynamic_params()
        estimator = MagicMock(side_effect=RuntimeError('shielding failed'))
        self.watts.PluginOpenMC.return_value.side_effect = lambda target, function: function()
        with patch.dict(sys.modules, {'core_design.shielding': SimpleNamespace(estimate_dynamic_shielding=estimator)}), \
             patch.object(utils, '_latest_statepoint_file', return_value='operating-bol.h5'), \
             patch.object(utils, 'openmc_depletion') as depletion, \
             patch.object(utils, '_run_lifecycle_snapshot_calculations') as snapshots:
            with self.assertRaisesRegex(RuntimeError, 'shielding failed'):
                utils.run_openmc(MagicMock(), MagicMock(), params)
            depletion.assert_not_called()
            snapshots.assert_not_called()
        self.assertNotIn('Out Of Vessel Shield Thickness', params)
        self.assertTrue(params['Shutdown Margin Calc'])
        self.assertTrue(params['Isothermal Temperature Coefficients'])
        self.assertEqual(params['Common Temperature'], 900)

    def test_fixed_depletion_does_not_import_shielding_or_require_early_thickness(self):
        params = self.params()
        with patch.dict(sys.modules, {'core_design.shielding': None}), \
             patch.object(utils, 'openmc_depletion', return_value=(150, 1000, 9000, None)):
            utils.run_depletion_analysis(params)
        self.assertEqual(params['Uranium Mass'], 10)
        self.assertNotIn('Shielding Working Directory', params)
        self.assertNotIn('Out Of Vessel Shield Thickness', params)

    def test_incomplete_dynamic_inputs_stop_before_plugin_or_openmc(self):
        params = self.params()
        params['Dynamic Shielding Calculation'] = True
        with self.assertRaisesRegex(ValueError, 'Declare shielding and vessel inputs before'):
            utils.run_openmc(MagicMock(), MagicMock(), params)
        self.watts.PluginOpenMC.assert_not_called()
        self.openmc.run.assert_not_called()

    def test_explicit_3d_workflow_rejects_dynamic_mode_before_transport(self):
        params = self.dynamic_params()
        with self.assertRaisesRegex(NotImplementedError, 'supported through run_openmc'):
            utils.run_openmc_3d(MagicMock(), MagicMock(), params)
        self.watts.PluginOpenMC.assert_not_called()
        self.openmc.run.assert_not_called()

    def test_requested_shutdown_analysis_does_not_bypass_operating_guard(self):
        for values in ([0.99, 0.98], [1.04, 1.02], [1.02, 1.03]):
            with self.subTest(values=values):
                params = self.params()

                def depletion(target):
                    self.record(target, [0.0, 100.0], values)

                with patch.object(utils, 'run_depletion_analysis', side_effect=depletion), \
                     patch.object(utils, '_run_lifecycle_snapshot_calculations') as snapshots:
                    with self.assertRaises(InvalidFuelLifetimeError):
                        utils._run_operating_depletion_and_lifecycle(
                            MagicMock(), params, True, False,
                        )
                    snapshots.assert_not_called()
                self.assertTrue(params['Shutdown Margin Calc'])
                self.assertIn('Fuel Lifetime Status', params)

    def test_2d_invalid_lifetime_stops_before_peaking_or_mass_exports(self):
        for values, expected_status in (
            ([0.99, 0.98, 0.97], SUBCRITICAL),
            ([1.06, 1.04, 1.02], EXTRAPOLATED),
            ([1.02, 1.02, 1.03], LOWER_BOUND),
        ):
            with self.subTest(status=expected_status):
                params = self.params(shutdown=True)
                times = [0.0, 100.0, 200.0]

                def corrected(_results, _height, core_radius, lifetime_params):
                    self.assertIs(lifetime_params, params)
                    self.record(lifetime_params, times, values)
                    return (params['Fuel Lifetime'], times, values, values, .9, 10, .8, 20)

                results = self.openmc.deplete.Results.return_value
                results.export_to_materials.reset_mock()
                with patch.object(utils, 'corrected_keff_2d', side_effect=corrected), \
                     patch.object(utils, 'compute_pin_peaking_factors') as peaking:
                    with self.assertRaises(InvalidFuelLifetimeError):
                        utils.openmc_depletion(params, MagicMock(), MagicMock())
                    peaking.assert_not_called()
                    results.export_to_materials.assert_not_called()
                self.assertEqual(params['Fuel Lifetime Status'], expected_status)
                self.assertEqual(params['Fuel Lifetime Simulated Endpoint (days)'], 200.0)
                if expected_status == SUBCRITICAL:
                    self.assertEqual(params['Fuel Lifetime'], 0.0)

    def results_3d(self, values):
        results = MagicMock()
        results.get_keff.return_value = (
            np.array([0.0, 100.0, 200.0]) * 86400.0,
            np.array([[value, 0.001] for value in values]),
        )
        material = MagicMock()
        material.get_mass.side_effect = lambda nuclide: {'U235': 1000.0, 'U238': 9000.0}[nuclide]
        results.export_to_materials.return_value = [material]
        return results

    def test_3d_subcritical_shutdown_then_operating_crossing(self):
        params = self.params(shutdown=True)
        shutdown = self.results_3d([0.90, 0.89, 0.88])
        operating = self.results_3d([1.04, 1.02, 0.98])
        self.openmc.deplete.Results.side_effect = [shutdown, operating]

        lifetime, mass235, mass238 = utils.openmc_depletion_3d(params, MagicMock(), MagicMock())
        self.assertEqual(lifetime, 0.0)
        self.assertEqual((mass235, mass238), (1000.0, 9000.0))
        self.assertEqual(params['keff 3D'], [0.90, 0.89, 0.88])
        self.assertNotIn('Fuel Lifetime Status', params)
        self.assertNotIn('Fuel Lifetime', params)
        self.assertNotIn('ERROR:', self.output.getvalue())

        params['Shutdown Margin Calc'] = False
        lifetime, _, _ = utils.openmc_depletion_3d(params, MagicMock(), MagicMock())
        self.assertEqual(lifetime, 150.0)
        self.assertEqual(params['Fuel Lifetime'], 150.0)
        self.assertEqual(params['Fuel Lifetime Status'], INTERPOLATED)
        self.assertFalse(params['Fuel Lifetime Extrapolated'])
        self.assertEqual(params['Fuel Lifetime Simulated Endpoint (days)'], 200.0)

    def test_3d_invalid_operating_lifetime_blocks_before_material_export(self):
        for values, expected_status in (
            ([0.99, 0.98, 0.97], SUBCRITICAL),
            ([1.06, 1.04, 1.02], EXTRAPOLATED),
            ([1.02, 1.02, 1.03], LOWER_BOUND),
        ):
            with self.subTest(status=expected_status):
                params = self.params()
                results = self.results_3d(values)
                self.openmc.deplete.Results.return_value = results
                with self.assertRaises(InvalidFuelLifetimeError):
                    utils.openmc_depletion_3d(params, MagicMock(), MagicMock())
                results.export_to_materials.assert_not_called()
                self.assertEqual(params['Fuel Lifetime Status'], expected_status)

    def test_shielding_conflict_stops_both_workflows_before_openmc(self):
        for workflow in (utils.run_openmc, utils.run_openmc_3d):
            for reactor_type in ('LTMR', 'GCMR', 'HPMR'):
                with self.subTest(workflow=workflow.__name__, reactor_type=reactor_type):
                    params = self.params()
                    params.update({
                        'reactor type': reactor_type,
                        'Dynamic Shielding Calculation': True,
                        'Out Of Vessel Shield Thickness': 0,
                    })
                    before = params.copy()
                    with self.assertRaisesRegex(ValueError, 'Remove this thickness input'):
                        workflow(MagicMock(), MagicMock(), params)
                    self.watts.PluginOpenMC.assert_not_called()
                    self.watts.Database.assert_not_called()
                    self.openmc.run.assert_not_called()
                    self.assertEqual(params, before)

    def test_run_openmc_preserves_diagnostics_and_restores_flags_after_error(self):
        params = self.params(shutdown=True)
        params['Isothermal Temperature Coefficients'] = True
        params['Temperature Perturbation'] = 100.0

        def depletion(target):
            self.record(target, [0.0, 100.0, 200.0], [1.06, 1.04, 1.02])
            target['_Depleted Fuel Materials XML'] = 'temporary-materials.xml'
            target['_Operating Fuel Material ID'] = 42
            target['Common Temperature'] = 300.0

        def plugin(target, function):
            self.assertIs(target, params)
            return function()

        self.watts.PluginOpenMC.return_value.side_effect = plugin
        with patch.object(utils, 'run_depletion_analysis', side_effect=depletion), \
             patch.object(utils, '_run_lifecycle_snapshot_calculations') as snapshots:
            with self.assertRaisesRegex(InvalidFuelLifetimeError, 'Extend the depletion schedule'):
                utils.run_openmc(MagicMock(), MagicMock(), params)
            snapshots.assert_not_called()

        self.assertTrue(params['Shutdown Margin Calc'])
        self.assertTrue(params['Isothermal Temperature Coefficients'])
        self.assertEqual(params['Common Temperature'], 900.0)
        self.assertNotIn('_Depleted Fuel Materials XML', params)
        self.assertNotIn('_Operating Fuel Material ID', params)
        self.assertEqual(params['Fuel Lifetime Status'], EXTRAPOLATED)
        self.assertEqual(params['Fuel Lifetime Simulated Endpoint (days)'], 200.0)
        self.assertAlmostEqual(params['Fuel Lifetime'], 300.0)


if __name__ == '__main__':
    unittest.main()
