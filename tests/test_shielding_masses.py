import math
import unittest

from reactor_engineering_evaluation.tools import calculate_shielding_masses


class ShieldingMassTests(unittest.TestCase):
    def shield_params(self, reactor_type='LTMR'):
        return {
            'reactor type': reactor_type,
            'In Vessel Shield Outer Radius': 55.0,
            'In Vessel Shield Inner Radius': 50.0,
            'Vessel Height': 100.0,
            'In Vessel Shield Material': 'B4C_natural',
            'Vessels Total Radius': 80.0,
            'Vessels Total Height': 150.0,
            'Out Of Vessel Shield Thickness': 20.0,
            'Out Of Vessel Shield Material': 'WEP',
            'Out Of Vessel Shield Effective Density Factor': 0.5,
        }

    def test_open_top_enclosure_volume_for_all_reactor_types(self):
        # Independent construction: outer solid cylinder minus the vessel void.
        # Total height includes one bottom slab, with no top slab.
        expected_volume = math.pi * (100.0**2 * 170.0 - 80.0**2 * 150.0)
        expected_mass = expected_volume * 1.1 * 0.5 / 1000
        for reactor_type in ('LTMR', 'GCMR', 'HPMR'):
            with self.subTest(reactor_type=reactor_type):
                params = self.shield_params(reactor_type)
                calculate_shielding_masses(params)
                self.assertAlmostEqual(params['Out Of Vessel Shield Mass'], expected_mass)
                self.assertEqual(params['Outer Shield Inner Radius'], 80.0)
                self.assertEqual(params['Outer Shield Outer Radius'], 100.0)

    def test_effective_density_scales_bottom_and_side_together(self):
        params = self.shield_params()
        calculate_shielding_masses(params)
        half_density_mass = params['Out Of Vessel Shield Mass']
        params['Out Of Vessel Shield Effective Density Factor'] = 1.0
        calculate_shielding_masses(params)
        self.assertAlmostEqual(params['Out Of Vessel Shield Mass'], 2 * half_density_mass)

    def test_zero_outer_thickness_has_no_side_or_bottom_mass(self):
        params = self.shield_params()
        params['Out Of Vessel Shield Thickness'] = 0.0
        calculate_shielding_masses(params)
        self.assertEqual(params['Out Of Vessel Shield Mass'], 0.0)
        self.assertEqual(params['Outer Shield Inner Radius'], params['Outer Shield Outer Radius'])
        self.assertGreater(params['In Vessel Shield Mass'], 0.0)

    def test_in_vessel_mass_retains_existing_annulus_calculation(self):
        params = self.shield_params()
        calculate_shielding_masses(params)
        expected_mass = 3.14 * (55.0**2 - 50.0**2) * 100.0 * 2.52 / 1000
        self.assertEqual(params['In Vessel Shield Mass'], expected_mass)
        params['In Vessel Shield Outer Radius'] = params['In Vessel Shield Inner Radius']
        calculate_shielding_masses(params)
        self.assertEqual(params['In Vessel Shield Mass'], 0.0)

    def test_recalculation_updates_outer_dimensions_and_mass(self):
        params = self.shield_params()
        calculate_shielding_masses(params)
        params['Out Of Vessel Shield Thickness'] = 10.0
        calculate_shielding_masses(params)
        expected_volume = math.pi * (90.0**2 * 160.0 - 80.0**2 * 150.0)
        self.assertEqual(params['Outer Shield Outer Radius'], 90.0)
        self.assertAlmostEqual(params['Out Of Vessel Shield Mass'], expected_volume * 1.1 * 0.5 / 1000)


if __name__ == '__main__':
    unittest.main()
