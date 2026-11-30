"""Evaluate actual constructed CSG regions using lightweight surface objects.

This checks partitioning and dimensions, not particle transport or dose physics.
"""

import copy
import itertools
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from shielding_test_support import load_shielding


class Region:
    def __init__(self, contains):
        self.contains = contains

    def __contains__(self, point):
        return self.contains(point)

    def __and__(self, other):
        return Region(lambda p: p in self and p in other)

    def __invert__(self):
        return Region(lambda p: p not in self)


class Surface:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

    def __pos__(self):
        return Region(lambda p: self.evaluate(p) >= 0)

    def __neg__(self):
        return Region(lambda p: self.evaluate(p) < 0)


class Cylinder(Surface):
    def evaluate(self, point):
        x, y, _ = point
        return x*x + y*y - self.r*self.r


class Plane(Surface):
    def evaluate(self, point):
        return point[2] - self.z0


class Sphere(Surface):
    def evaluate(self, point):
        return sum((v - getattr(self, k, 0))**2 for v, k in zip(point, ('x0', 'y0', 'z0'))) - self.r**2


class Material:
    ids = itertools.count(1)

    def __init__(self, name=None, temperature=None):
        self.name, self.temperature = name, temperature
        self.id = next(self.ids)
        self.elements, self.sab = [], []

    def set_density(self, units, density):
        self.density = density

    def add_element(self, *args):
        self.elements.append(args)

    def add_s_alpha_beta(self, *args, **kwargs):
        self.sab.append((args, kwargs))

    def clone(self):
        result = copy.deepcopy(self)
        result.id = next(self.ids)
        return result

    @staticmethod
    def mix_materials(materials, fractions, method, name=None):
        result = Material(name)
        result.components = list(zip(materials, fractions))
        return result


class Materials(list):
    pass


class ShieldingGeometryTests(unittest.TestCase):
    def setUp(self):
        self.solver, self.materials, self.openmc = load_shielding()
        self.openmc.ZCylinder = Cylinder
        self.openmc.ZPlane = Plane
        self.openmc.Sphere = Sphere
        self.openmc.Cell = lambda **kw: SimpleNamespace(**kw)
        self.openmc.Universe = lambda cells: SimpleNamespace(cells={i: c for i, c in enumerate(cells)})
        self.openmc.Geometry = lambda universe: SimpleNamespace(root_universe=universe)
        self.openmc.Materials = Materials
        self.openmc.Model = lambda **kw: SimpleNamespace(**kw, run=MagicMock())
        self.params = {
            'Vessels Total Height': 150,
            'Out Of Vessel Shield Material': 'WEP',
            'Out Of Vessel Shield Effective Density Factor': 0.5,
            'cross_sections_xml_location': 'xs.xml',
        }
        self.source = {'radius_cm': 80, 'probabilities': [1 / 11] * 11}
        wep = Material('WEP')
        wep.set_density('g/cm3', 1.1)
        concrete = Material('ordinary_concrete')
        concrete.set_density('g/cm3', 2.3)
        self.catalog = {'WEP': wep, 'ordinary_concrete': concrete}

    def model(self, thickness):
        with patch.object(self.solver, 'collect_shielding_materials_data', return_value=self.catalog):
            return self.solver._make_candidate_neutron_model(self.params, self.source, thickness)

    def containing_cells(self, model, point):
        return [c for c in model.geometry.root_universe.cells.values() if point in c.region]

    def test_side_bottom_and_open_top_have_correct_materials(self):
        model, cells, materials, data = self.model(20)
        # Vessel top is 10 cm below the opening; its bottom is at -160 cm.
        for point in ((90, 0, -50), (0, 0, -170), (90, 0, -170)):
            with self.subTest(point=point):
                found = self.containing_cells(model, point)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].name, 'WEP shield')
                self.assertAlmostEqual(found[0].fill.density, 0.55)
        for point in ((0, 0, -5), (90, 0, -5), (0, 0, -50)):
            with self.subTest(point=point):
                found = self.containing_cells(model, point)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].name, 'pit void')
        self.assertEqual(data['pit_bottom'], -190)
        self.assertEqual(len(cells), 6)
        self.assertEqual(len(materials), 6)
        self.assertEqual(self.catalog['WEP'].density, 1.1)

    def test_neutron_world_partition_has_no_overlaps_or_gaps(self):
        for thickness in (0, 20):
            model, _, _, data = self.model(thickness)
            for radius in (0, 79, 85, 105, 112, 130, 180, 299):
                for z in (-385, -200, -185, -170, -155, -100, -5, 5, 35):
                    if radius < data['world_radius'] and data['world_bottom'] < z < data['world_top']:
                        with self.subTest(thickness=thickness, radius=radius, z=z):
                            self.assertEqual(len(self.containing_cells(model, (radius, 0, z))), 1)

    def test_zero_thickness_has_no_shield_cell(self):
        model, _, _, _ = self.model(0)
        self.assertNotIn('WEP shield', [c.name for c in model.geometry.root_universe.cells.values()])

    def test_concrete_zones_have_positive_consistent_volumes(self):
        _, cells, _, data = self.model(20)
        for cell, zone in zip(cells, data['concrete_zones']):
            expected = math.pi * (zone['r_outer_cm']**2 - zone['r_inner_cm']**2) * (zone['z_upper_cm'] - zone['z_lower_cm'])
            self.assertAlmostEqual(cell.volume, expected)
            self.assertGreater(cell.volume, 0)
        self.assertEqual(data['concrete_activation_depth_edges_cm'], [0, 5, 25, 200])

    def test_shielding_catalog_retains_operating_material_objects(self):
        ss304, fuel = Material('SS304'), Material('fuel')
        operating = {'SS304': ss304, 'fuel': fuel}
        self.openmc.Material = Material
        with patch.object(self.materials, 'collect_materials_data', return_value=operating):
            catalog = self.materials.collect_shielding_materials_data({'Common Temperature': 900})
        self.assertIs(catalog['fuel'], fuel)
        self.assertIs(catalog['SS304'], ss304)
        self.assertIs(catalog['stainless_steel'], ss304)
        self.assertIs(catalog['SA508'], catalog['low_alloy_steel'])
        self.assertEqual(catalog['WEP'].density, 1.1)
        self.assertEqual(catalog['ordinary_concrete'].density, 2.3)
        self.assertAlmostEqual(sum(f for _, f in catalog['WEP'].components), 1)

    def test_invalid_activation_zone_depths_are_rejected(self):
        for boundaries in ([25, 5], [5, 5], [-1], [200], [float('nan')]):
            with self.subTest(boundaries=boundaries), self.assertRaises(ValueError):
                self.solver._concrete_activation_depth_edges({
                    'Shielding Concrete Activation Zone Boundaries': boundaries})

    def test_photon_geometry_removes_reactor_and_shield_and_retries_zero_tally(self):
        _, cells, materials, data = self.model(20)
        for material in materials:
            material.get_decay_photon_energy = MagicMock()
            material.get_decay_photon_energy.return_value.integral.return_value = 1000
        self.openmc.data.dose_coefficients.return_value = ([1, 2], [0.1, 0.2])
        results = iter((0.0, 1.0))
        statepoint = self.openmc.StatePoint.return_value.__enter__.return_value
        statepoint.get_tally.side_effect = lambda **kw: SimpleNamespace(mean=[next(results)], std_dev=[0.1])
        models, particle_counts = [], []
        def make_model(**kw):
            model = SimpleNamespace(**kw)
            model.run = lambda: particle_counts.append(model.settings.particles)
            models.append(model)
            return model
        self.openmc.Model = make_model
        with TemporaryDirectory() as directory:
            with patch.object(self.solver, 'collect_shielding_materials_data', return_value=self.catalog), \
                 patch.object(self.solver, '_latest_statepoint', return_value=Path('unused.h5')), \
                 patch.object(self.solver, '_shielding_status'):
                dose, std, rate = self.solver._photon_dose_rate(
                    self.params, materials, data, Path(directory))
        self.assertEqual(particle_counts, [50000, 200000])
        self.assertGreater(dose, 0)
        self.assertAlmostEqual(std / dose, 0.1)
        self.assertEqual(rate, 6000)
        model = models[0]
        found = self.containing_cells(model, (90, 0, -50))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, 'empty pit after reactor removal')
        self.assertEqual(len(self.containing_cells(model, (0, 0, 30))), 1)


if __name__ == '__main__':
    unittest.main()
