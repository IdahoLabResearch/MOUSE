# Copyright 2025, Battelle Energy Alliance, LLC, ALL RIGHTS RESERVED
"""Add the BOL shielding source tallies without changing core geometry."""

import math
import openmc


def add_dynamic_shielding_tallies(params, core_geometry, tallies, group_edges):
    """Tally the existing outer radial vacuum boundary only in dynamic mode.

    Lifecycle snapshots use depleted-material overrides and do not need these
    source tallies. Fixed-thickness models return before inspecting geometry.
    """
    if not params.get('Dynamic Shielding Calculation', False):
        return
    if params.get('_Depleted Fuel Materials XML'):
        return
    boundaries = [
        surface for surface in core_geometry.get_all_surfaces().values()
        if isinstance(surface, openmc.ZCylinder)
        and surface.boundary_type == 'vacuum'
        and math.isclose(surface.r, params['Core Radius'], rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(surface.x0, 0.0, rel_tol=0.0, abs_tol=1e-9)
        and math.isclose(surface.y0, 0.0, rel_tol=0.0, abs_tol=1e-9)
    ]
    if len(boundaries) != 1:
        raise ValueError(
            'Dynamic shielding requires exactly one centered cylindrical '
            'vacuum boundary at Core Radius; '
            f'found {len(boundaries)} for {params.get("reactor type", "the reactor")}. '
            'Check the core geometry before estimating shielding.'
        )

    leakage = openmc.Tally(name='boc_shielding_leakage_current')
    leakage.filters = [openmc.SurfaceFilter(boundaries[0]), openmc.EnergyFilter(group_edges)]
    leakage.scores = ['current']
    kappa = openmc.Tally(name='boc_total_kappa_fission')
    kappa.scores = ['kappa-fission']
    tallies.extend([leakage, kappa])
