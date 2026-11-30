# Copyright 2025, Battelle Energy Alliance, LLC, ALL RIGHTS RESERVED
"""Validate shielding inputs without importing OpenMC or running transport.

Only out-of-vessel thickness can be estimated. In-vessel thickness remains a
user input. Validate user inputs before estimation, and validate the resolved
thickness separately before mass calculations so solver output is not mistaken
for a conflicting user input.
"""

import math
import warnings


DYNAMIC_SHIELDING = 'Dynamic Shielding Calculation'
OUTER_THICKNESS = 'Out Of Vessel Shield Thickness'

SHIELDING_GEOMETRY_INPUTS = (
    'Core Radius',
    'In Vessel Shield Thickness',
    'Active Height',
    'Axial Reflector Thickness',
    'Vessel Thickness',
    'Vessel Lower Plenum Height',
    'Vessel Upper Plenum Height',
    'Vessel Upper Gas Gap',
    'Vessel Bottom Depth',
    'Vessel Material',
    'Gap Between Vessel And Guard Vessel',
    'Guard Vessel Thickness',
    'Guard Vessel Material',
    'Gap Between Guard Vessel And Cooling Vessel',
    'Cooling Vessel Thickness',
    'Cooling Vessel Material',
    'Gap Between Cooling Vessel And Intake Vessel',
    'Intake Vessel Thickness',
    'Intake Vessel Material',
)


def validate_dynamic_shielding_inputs(params):
    """Reject conflicting dynamic inputs, allowing legacy late fixed inputs.

    Existing examples declare fixed shielding after OpenMC runs, so this early
    workflow check deliberately does not require fixed thickness to be present.
    """
    dynamic = params.get(DYNAMIC_SHIELDING, False)
    if not isinstance(dynamic, bool):
        raise ValueError(f"'{DYNAMIC_SHIELDING}' must be True or False.")
    if dynamic and OUTER_THICKNESS in params:
        raise ValueError(
            "Dynamic shielding is enabled, but 'Out Of Vessel Shield Thickness' "
            "was also supplied. Remove this thickness input so MOUSE can "
            "estimate it. Use 'Shielding Initial Upper Thickness' to configure "
            "the search starting thickness instead."
        )
    return dynamic


def validate_shielding_inputs(params):
    """Validate a complete user shielding configuration before estimation."""
    if not validate_dynamic_shielding_inputs(params):
        validate_resolved_shielding_thickness(params)


def validate_resolved_shielding_thickness(params):
    """Return a finite nonnegative thickness in cm, warning when it is zero.

    This check accepts either a supplied fixed thickness or a solver result.
    It does not reapply the dynamic user-input conflict check.
    """
    if OUTER_THICKNESS not in params:
        if params.get(DYNAMIC_SHIELDING, False):
            raise ValueError(
                "No estimated 'Out Of Vessel Shield Thickness' is available. "
                "Complete dynamic shielding estimation before calculating "
                "shield masses."
            )
        raise ValueError(
            "'Out Of Vessel Shield Thickness' is required when dynamic "
            "shielding is disabled. Supply a thickness or enable "
            "'Dynamic Shielding Calculation'."
        )
    value = params[OUTER_THICKNESS]
    message = (
        "'Out Of Vessel Shield Thickness' must be a finite, nonnegative "
        "number in cm (0 is allowed)."
    )
    if isinstance(value, bool):
        raise ValueError(message)
    try:
        thickness = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(message) from error
    if not math.isfinite(thickness) or thickness < 0:
        raise ValueError(message)
    if thickness == 0:
        warnings.warn(
            "Out-of-vessel shield thickness is 0 cm. No out-of-vessel "
            "shielding is included in the mass and cost calculations.",
            UserWarning,
            stacklevel=2,
        )
    return thickness


def require_dynamic_shielding_inputs(params):
    """Require geometry, material, and data inputs before dynamic transport."""
    required = SHIELDING_GEOMETRY_INPUTS + (
        'In Vessel Shield Material', 'Out Of Vessel Shield Material',
        'Out Of Vessel Shield Effective Density Factor', 'Power MWt',
        'cross_sections_xml_location', 'simplified_chain_thermal_xml',
    )
    missing = [name for name in required if name not in params]
    if missing:
        raise ValueError(
            'Dynamic shielding requires these inputs before run_openmc(): '
            + ', '.join(missing)
            + '. Declare shielding and vessel inputs before calling run_openmc.'
        )
