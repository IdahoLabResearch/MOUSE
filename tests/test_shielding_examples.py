"""Execute example input/engineering paths without transport or workbook writes.

The geometry, fuel accounting, balance-of-plant, vessel and shield mass helpers
are real. Material densities use the app's reference catalog. OpenMC outputs
and the final workbook export are test doubles; no dose/lifetime is predicted.
"""

import ast
from contextlib import redirect_stdout
from io import StringIO
import inspect
import json
import os
import runpy
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import warnings

import numpy as np

from core_design.shielding_inputs import (
    require_dynamic_shielding_inputs, validate_dynamic_shielding_inputs,
    validate_resolved_shielding_thickness,
)
from shielding_test_support import ROOT, _load


CASES = {
    'LTMR': 'watts_exec_LTMR',
    'GCMR': 'watts_exec_GCMR_Design_A',
    'HPMR': 'watts_exec_HPMR',
}


class ShieldingExampleTests(unittest.TestCase):
    def execute_example(self, reactor, dynamic=False, extrapolated=False, fixed_override=False):
        base = CASES[reactor]
        path = ROOT / 'examples' / (base + ('_dynamic_shielding' if dynamic else '') + '.py')
        raw_densities = json.loads((ROOT / 'webapp/materials_densities.json').read_text())
        catalog = {
            name: SimpleNamespace(density=float(density))
            for name, density in raw_densities[reactor].items()
        }
        materials = ModuleType('core_design.openmc_materials_database')
        materials.collect_materials_data = lambda params: catalog
        correction = ModuleType('core_design.correction_factor')
        correction.corrected_keff_2d = MagicMock()
        correction.corrected_keff_static = MagicMock()
        openmc = MagicMock()
        watts = ModuleType('watts')

        class Parameters(dict):
            def update(self, values):
                super().update(values)
                if fixed_override and 'Dynamic Shielding Calculation' in values:
                    self['Dynamic Shielding Calculation'] = False
                    self['Out Of Vessel Shield Thickness'] = 39.37

        watts.Parameters = Parameters
        cost = ModuleType('cost.cost_estimation')
        cost_inputs, run_inputs = [], []

        def estimate(database):
            self.assertEqual(database, 'cost/Cost_Database.xlsx')
            cost_inputs.append(dict(inspect.currentframe().f_back.f_locals['params']))

        cost.detailed_bottom_up_cost_estimate = estimate
        stubs = {
            'openmc': openmc, 'openmc.deplete': openmc.deplete,
            'watts': watts, 'matplotlib': MagicMock(),
            'matplotlib.pyplot': MagicMock(), 'matplotlib.patches': MagicMock(),
            'core_design.openmc_materials_database': materials,
            'core_design.correction_factor': correction,
            'cost.cost_estimation': cost,
        }
        output = StringIO()
        with patch.dict(sys.modules, stubs), warnings.catch_warnings(), redirect_stdout(output):
            utils = _load('_example_utils', 'core_design/utils.py')

            def run_openmc(builder, monitor, params):
                run_inputs.append(dict(params))
                mode = validate_dynamic_shielding_inputs(params)
                if mode:
                    require_dynamic_shielding_inputs(params)
                    params.update({
                        'Out Of Vessel Shield Thickness': 60.0,
                        'Estimated Shutdown Dose Rate (mrem/h)': 0.4,
                        'Shielding Thickness Extrapolated': extrapolated,
                        'Shielding Dose Criterion Met': not extrapolated,
                        'Shielding Dose Criterion Estimated Met': True,
                        'Shielding Calculation Directory': 'synthetic-test-results',
                    })
                params.update({'Fuel Lifetime': 1500.0, 'Fuel Lifetime Status': 'Interpolated k=1 crossing',
                               'Mass U235': 20000.0, 'Mass U238': 80000.0, 'Uranium Mass': 100.0})

            utils.run_openmc = run_openmc
            with patch.dict(sys.modules, {'core_design.utils': utils}):
                drums = _load('_example_drums', 'core_design/drums.py')
                template = _load('_example_template', f'core_design/openmc_template_{reactor}.py')
                with patch.dict(sys.modules, {
                    'core_design.drums': drums,
                    f'core_design.openmc_template_{reactor}': template,
                }):
                    namespace = runpy.run_path(str(path))
        self.assertEqual(len(run_inputs), 1)
        self.assertEqual(len(cost_inputs), 1)
        self.assertGreater(cost_inputs[0]['Out Of Vessel Shield Mass'], 0)
        return namespace['params'], run_inputs[0], output.getvalue()

    def assert_same_inputs(self, fixed, dynamic, allowed_differences=()):
        differences = set(allowed_differences)
        self.assertTrue(set(fixed).issubset(dynamic), set(fixed) - set(dynamic))
        for key in fixed:
            if key not in differences:
                with self.subTest(parameter=key):
                    np.testing.assert_equal(fixed[key], dynamic[key])

    def test_dynamic_examples_reach_cost_boundary_with_complete_early_inputs(self):
        for reactor in CASES:
            with self.subTest(reactor=reactor):
                fixed, fixed_start, _ = self.execute_example(reactor)
                dynamic, dynamic_start, report = self.execute_example(reactor, dynamic=True)
                self.assertNotIn('Out Of Vessel Shield Thickness', dynamic_start)
                require_dynamic_shielding_inputs(dynamic_start)
                self.assertNotIn('Out Of Vessel Shield Thickness', fixed_start)
                self.assert_same_inputs(fixed, dynamic, {
                    'cross_sections_xml_location', 'simplified_chain_thermal_xml',
                    'Out Of Vessel Shield Thickness', 'Outer Shield Outer Radius',
                    'Out Of Vessel Shield Mass',
                })
                self.assertEqual(dynamic['Out Of Vessel Shield Thickness'], 60)
                self.assertIn('A statistically usable direct dose tally', report)

    def test_dynamic_example_can_be_switched_to_fixed_without_result_flags(self):
        for reactor in CASES:
            with self.subTest(reactor=reactor):
                fixed, _, _ = self.execute_example(reactor)
                switched, _, report = self.execute_example(reactor, dynamic=True, fixed_override=True)
                self.assert_same_inputs(fixed, switched, {
                    'cross_sections_xml_location', 'simplified_chain_thermal_xml',
                })
                self.assertNotIn('Shielding Thickness Extrapolated', switched)
                self.assertIn('User-defined out-of-vessel shield thickness', report)

    def test_extrapolation_is_explicit_in_each_example_report(self):
        for reactor in CASES:
            with self.subTest(reactor=reactor):
                _, _, report = self.execute_example(reactor, dynamic=True, extrapolated=True)
                self.assertIn('Thickness is extrapolated', report)
                self.assertIn('without a directly passing photon tally', report)

    def test_dynamic_data_paths_can_be_overridden_without_editing_files(self):
        for reactor in CASES:
            with self.subTest(reactor=reactor), patch.dict(os.environ, {
                'MOUSE_CROSS_SECTIONS': '/tmp/test-xs.xml',
                'MOUSE_DEPLETION_CHAIN': '/tmp/test-chain.xml',
            }):
                _, before_run, _ = self.execute_example(reactor, dynamic=True)
                self.assertEqual(before_run['cross_sections_xml_location'], '/tmp/test-xs.xml')
                self.assertEqual(before_run['simplified_chain_thermal_xml'], '/tmp/test-chain.xml')

    def test_example_warning_filters_do_not_hide_zero_thickness_warning(self):
        found = 0
        for path in (ROOT / 'examples').glob('*.py'):
            tree = ast.parse(path.read_text())
            filters = [node for node in tree.body if isinstance(node, ast.Expr)
                       and isinstance(node.value, ast.Call)
                       and isinstance(node.value.func, ast.Attribute)
                       and isinstance(node.value.func.value, ast.Name)
                       and node.value.func.value.id == 'warnings'
                       and node.value.func.attr == 'filterwarnings']
            if not filters:
                continue
            found += 1
            with self.subTest(example=path.name), warnings.catch_warnings(record=True) as captured:
                fragment = ast.Module(body=filters, type_ignores=[])
                exec(compile(fragment, str(path), 'exec'), {'warnings': warnings})
                validate_resolved_shielding_thickness({'Out Of Vessel Shield Thickness': 0})
                self.assertEqual(len(captured), 1)
                self.assertIn('No out-of-vessel shielding', str(captured[0].message))
        self.assertGreater(found, 0)


if __name__ == '__main__':
    unittest.main()
