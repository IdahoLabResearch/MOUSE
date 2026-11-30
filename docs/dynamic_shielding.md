# Fixed and dynamic shielding

MOUSE supports supplied or estimated **out-of-vessel** shielding thickness for
LTMR, GCMR, and HPMR through the standard `run_openmc` workflow. In-vessel shield
thickness remains a user input, including zero for designs without that shield.

The estimator targets shutdown photon dose from activated concrete after
irradiation, decay, and removal of the reactor and outer shield. It does not
calculate the operating dose outside the reactor. It is a coarse model for
cost-estimation studies, not a qualified shielding design.

## Examples

Run these commands from the repository root in an environment with OpenMC and
WATTS installed:

| Design | Supplied thickness | Estimated thickness |
| --- | --- | --- |
| LTMR | `python -m examples.watts_exec_LTMR` | `python -m examples.watts_exec_LTMR_dynamic_shielding` |
| GCMR | `python -m examples.watts_exec_GCMR_Design_A` | `python -m examples.watts_exec_GCMR_Design_A_dynamic_shielding` |
| HPMR | `python -m examples.watts_exec_HPMR` | `python -m examples.watts_exec_HPMR_dynamic_shielding` |

Each dynamic example retains its paired example's reactor and economic inputs.
It moves shielding and vessel inputs before OpenMC, replaces the supplied outer
thickness with search controls, and reports whether the result is extrapolated.
The dynamic examples use a full-chain data path by default because the
fuel-only simplified chain used by some fixed examples may omit the activation
products or photon spectra needed for this calculation.

## Input rules

| Dynamic switch | Outer thickness input | Behavior |
| --- | --- | --- |
| `True` | Omitted | Estimate thickness. |
| `True` | Present, including `0` or `None` | Error instructing the user to remove the thickness input. |
| `False` or omitted | Finite positive value | Use the supplied thickness. |
| `False` or omitted | `0` | Accept it and warn that outer shielding contributes no mass or cost. |
| `False` or omitted | Omitted | Error before shield mass calculation. |

Negative, nonnumeric, or nonfinite fixed thicknesses are rejected. Thickness
units are cm. The existing examples explicitly keep the zero-thickness warning
visible even where other warnings are suppressed.

For fixed thickness, retain the established input:

```python
params['Dynamic Shielding Calculation'] = False  # optional; False is the default
params['Out Of Vessel Shield Thickness'] = 39.37  # cm
```

For dynamic thickness, omit the outer thickness key entirely:

```python
params.update({
    'Dynamic Shielding Calculation': True,
    'Shielding Dose Limit': 0.5,  # mrem/h after shutdown
    'Shielding Initial Upper Thickness': 50.0,  # cm; first search trial
    'Shielding Maximum Thickness': 300.0,  # cm
})
```

`Shielding Initial Upper Thickness` is a search setting, not a fixed design
thickness. After successful estimation, MOUSE writes the result into
`Out Of Vessel Shield Thickness` for the existing mass and cost calculations.
Remove that output key before reusing the same parameter dictionary for a new
dynamic run; otherwise it is treated as a conflicting supplied thickness.

Dynamic runs need core dimensions, in-vessel shielding inputs, outer shield
material and effective density factor, and all vessel inputs before
`run_openmc`. The examples show the complete ordering. Fixed examples retain
their existing ordering, where shielding can be declared after OpenMC.

## Data and runtime requirements

Dynamic shielding requires OpenMC 0.14 or newer with its executable and depletion
support, WATTS, and compatible nuclear data. The cross-section library must
include neutron and photon interaction data for the selected materials. The
depletion chain must retain concrete activation reactions/products and
decay-photon spectra. The legacy parameter name `simplified_chain_thermal_xml`
also selects this activation chain; a simplified chain without photon sources
will fail. Missing photon data for diagnostic products such as Na24, Mn54, Fe59,
and Co60 is reported by the solver and can lead to underestimated dose.

Edit the data paths in each dynamic example, or set:

```bash
export MOUSE_CROSS_SECTIONS=/absolute/path/to/cross_sections.xml
export MOUSE_DEPLETION_CHAIN=/absolute/path/to/activation_capable_chain.xml
python -m examples.watts_exec_LTMR_dynamic_shielding
```

These variables override the dynamic examples' site-specific INL data paths.
They do not change the paired fixed examples. The same selected chain is used
for fuel depletion and concrete activation, so it must support both.

The separate `run_openmc_3d` workflow rejects dynamic shielding because the
current estimator uses the 2D leakage correction. Fixed-thickness 3D runs remain
supported. The standard LTMR, GCMR, and HPMR examples use `run_openmc`.

## Geometry and search settings

Both modes calculate outer shield mass from an annular side wall and one full
bottom slab, with an open top. The slab spans the outer shield radius and has
the same thickness as the side wall. The effective density factor applies to
both volumes; it also scales the outer material density in transport. The WEP
nominal density, when overridden, is used in both transport and engineering mass.

Adding the bottom slab increases masses and associated costs relative to older
side-only MOUSE results, even when the supplied thickness is unchanged.

The dynamic examples expose dose, irradiation/decay, detector, pit, particle-count,
retry, and thickness-search settings together. Their reference settings use
60 years of irradiation, 90 days of decay, and a detector sphere centered 30 cm
above the pit opening. These are explicit model assumptions. Irradiation years
are independent of the economic `Levelization Period`; update both when needed.

The solver uses BOL core leakage, transports it through the specified vessels,
then evaluates candidate outer shield thicknesses using neutron activation and
shutdown photon transport. It runs before fuel depletion and is not repeated
for lifecycle temperature or shutdown-margin snapshots. `Shielding Thickness
Tolerance` controls search spacing/refinement; it does not guarantee that the
selected thickness is the exact minimum within that tolerance.

## Extrapolation and result status

A zero-score photon tally is unresolved, not proof of zero physical dose.
Candidates with excessive relative statistical uncertainty are also unresolved.
The solver first retries photon transport and, when needed, the complete
activation-plus-photon candidate at higher particle counts.

When no usable direct passing result is found, the solver may fit a decreasing
exponential tail to the two thickest statistically usable positive-dose points.
Zero-score and rejected points are excluded. The fit adds
`Shielding Extrapolation Confidence Multiplier × standard deviation` to each
dose point, predicts the target crossing, and rounds thickness upward subject
to the configured maximum. The default multiplier of 1.645 adds a dose-point
margin; it does not establish a 95% confidence bound on required thickness or
account for error in the attenuation model.

| Output | Interpretation |
| --- | --- |
| `Out Of Vessel Shield Thickness` | Selected thickness used for mass and cost. |
| `Shielding Dose Criterion Met` | A statistically usable direct tally at the selected thickness meets the target. |
| `Shielding Dose Criterion Estimated Met` | A direct passing result or accepted extrapolation is available. |
| `Shielding Thickness Extrapolated` | The selected thickness relies on a tail fit rather than a directly passing tally. |
| `Estimated Shutdown Dose Rate (mrem/h)` | Directly tallied or fitted dose, depending on the extrapolation flag. |
| `Estimated Shutdown Dose Rate Std Dev (mrem/h)` | Direct statistical uncertainty; unavailable (`NaN`) for an extrapolated dose. |
| `Shielding Calculation Directory` | Directory containing detailed inputs and results. |

Accepted extrapolated thicknesses can proceed to costing with those flags.
Invalid fits, insufficient usable points, and above-maximum predictions fail
the case. MOUSE does not silently substitute the maximum or a user-supplied
fallback thickness. Shielding extrapolation does not relax the separate
fuel-lifetime eligibility rules for costing; see [fuel lifetime](fuel_lifetime.md).

## Outputs and verification

The dynamic examples write persistent details under `shielding_runs/LTMR`,
`shielding_runs/GCMR`, or `shielding_runs/HPMR`. Each execution creates a unique
run directory. Inspect `shielding_inputs.json`, `shielding_leakage_source.json`,
candidate results, and `shielding_summary.json`; search failures produce
`shielding_failure.json`. Transport/input errors may stop before a search
failure summary is written. Generated shielding directories are ignored by Git.

The normal detailed cost workbook is written beside the example with the suffix
`_output.xlsx`, keeping fixed and dynamic example outputs distinct.

Automated tests check example ordering, input compatibility, result reporting,
and the analytic mass calculations with transport and workbook export replaced
by test doubles. They do not establish numerical dose or lifetime results for
these reference designs. Full OpenMC runs of all three dynamic examples remain
necessary to validate transport and data compatibility; those runs require the
OpenMC environment and nuclear data described above.
