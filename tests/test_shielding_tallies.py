import ast
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from shielding_test_support import ROOT, _load, load_shielding


class Cylinder:
    def __init__(self, r=50, boundary_type='vacuum', x0=0, y0=0):
        self.r, self.boundary_type = r, boundary_type
        self.x0, self.y0 = x0, y0


class ShieldingTallyTests(unittest.TestCase):
    def setUp(self):
        solver, _, self.openmc = load_shielding()
        self.edges = solver.GROUP_EDGES_EV
        self.openmc.ZCylinder = Cylinder
        self.openmc.Tally = lambda name: SimpleNamespace(name=name)
        self.openmc.SurfaceFilter = lambda surface: SimpleNamespace(surface=surface)
        self.openmc.EnergyFilter = lambda edges: SimpleNamespace(edges=edges)
        with patch.dict(sys.modules, {'openmc': self.openmc}):
            self.module = _load('_shielding_tallies_test', 'core_design/shielding_tallies.py')
        self.boundary = Cylinder()
        self.geometry = MagicMock()
        self.geometry.get_all_surfaces.return_value = {
            1: Cylinder(r=10, boundary_type='transmission'),
            2: self.boundary,
            3: SimpleNamespace(boundary_type='vacuum'),
        }

    def test_all_templates_use_existing_boundary_and_matching_energy_groups(self):
        for reactor in ('LTMR', 'GCMR', 'HPMR'):
            with self.subTest(reactor=reactor):
                # Execute the actual energy-group assignment and helper call
                # from each template. This checks the three wiring points
                # without pretending to run their full reactor geometries.
                tree = ast.parse((ROOT / f'core_design/openmc_template_{reactor}.py').read_text())
                build = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == f'build_openmc_model_{reactor}')
                nodes = [n for n in build.body if (
                    isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'group_edges' for t in n.targets)
                ) or (
                    isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                    and isinstance(n.value.func, ast.Name) and n.value.func.id == 'add_dynamic_shielding_tallies'
                )]
                self.assertEqual(len(nodes), 2)
                for dynamic in (False, True):
                    tallies = [SimpleNamespace(name='existing_tally')]
                    namespace = {
                        'np': np, 'params': {'reactor type': reactor, 'Core Radius': 50,
                                            'Dynamic Shielding Calculation': dynamic},
                        'core_geometry': self.geometry, 'tallies_file': tallies,
                        'add_dynamic_shielding_tallies': self.module.add_dynamic_shielding_tallies,
                    }
                    fragment = ast.Module(body=nodes, type_ignores=[])
                    exec(compile(fragment, str(ROOT / f'core_design/openmc_template_{reactor}.py'), 'exec'), namespace)
                    self.assertEqual(tallies[0].name, 'existing_tally')
                    if not dynamic:
                        self.assertEqual(len(tallies), 1)
                        continue
                    self.assertEqual(len(tallies), 3)
                    leakage, kappa = tallies[1:]
                    self.assertEqual(leakage.name, 'boc_shielding_leakage_current')
                    self.assertEqual(leakage.scores, ['current'])
                    self.assertIs(leakage.filters[0].surface, self.boundary)
                    np.testing.assert_array_equal(leakage.filters[1].edges, self.edges)
                    self.assertEqual(kappa.name, 'boc_total_kappa_fission')
                    self.assertEqual(kappa.scores, ['kappa-fission'])

    def test_fixed_and_lifecycle_models_skip_geometry_inspection(self):
        for params in ({}, {'Dynamic Shielding Calculation': False},
                       {'Dynamic Shielding Calculation': True, '_Depleted Fuel Materials XML': 'snapshot.xml'}):
            self.module.add_dynamic_shielding_tallies(params, self.geometry, [], self.edges)
        self.geometry.get_all_surfaces.assert_not_called()

    def test_missing_ambiguous_or_off_center_boundaries_fail_before_adding_tallies(self):
        for surfaces in ({}, {1: Cylinder(), 2: Cylinder()}, {1: Cylinder(x0=2)},
                         {1: Cylinder(r=49)}, {1: Cylinder(boundary_type='reflective')}):
            with self.subTest(surfaces=surfaces):
                self.geometry.get_all_surfaces.return_value = surfaces
                tallies = []
                with self.assertRaisesRegex(ValueError, 'exactly one centered cylindrical vacuum boundary'):
                    self.module.add_dynamic_shielding_tallies(
                        {'Dynamic Shielding Calculation': True, 'Core Radius': 50},
                        self.geometry, tallies, self.edges)
                self.assertEqual(tallies, [])


if __name__ == '__main__':
    unittest.main()
