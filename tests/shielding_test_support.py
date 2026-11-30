"""Load the real shielding code with isolated OpenMC imports for unit tests.

These stubs do not simulate transport. Geometry tests evaluate the constructed
CSG regions numerically; search tests replace expensive candidate evaluations.
"""

import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_shielding():
    openmc = MagicMock()
    openmc.__version__ = '0.14.0'
    openmc.config = {}
    correction = ModuleType('core_design.correction_factor')
    correction.corrected_keff_static = MagicMock()
    with patch.dict(sys.modules, {
        'openmc': openmc,
        'openmc.deplete': openmc.deplete,
        'core_design.correction_factor': correction,
    }):
        materials = _load('_shielding_materials_test', 'core_design/openmc_materials_database.py')
        with patch.dict(sys.modules, {'core_design.openmc_materials_database': materials}):
            shielding = _load('_shielding_test', 'core_design/shielding.py')
    return shielding, materials, openmc
