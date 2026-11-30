# Copyright 2025, Battelle Energy Alliance, LLC, ALL RIGHTS RESERVED

"""
This script performs a bottom-up cost estimate for a Gas Cooled Microreactor (GCMR).
OpenMC is used for core design calculations, and other Balance of Plant components are estimated.
Dynamic-shielding counterpart of watts_exec_GCMR_Design_A.py.
Only outer shield thickness is estimated; the reactor and economic inputs are retained.
Users can modify parameters in the "params" dictionary below.
See docs/dynamic_shielding.md for data requirements and interpretation.
"""

import os
import numpy as np
import watts  # Simulation workflows for one or multiple codes
from core_design.openmc_template_GCMR import *
from core_design.utils import *
from core_design.drums import *
from reactor_engineering_evaluation.fuel_calcs import fuel_calculations
from reactor_engineering_evaluation.BOP import *
from reactor_engineering_evaluation.vessels_calcs import *
from reactor_engineering_evaluation.tools import *
from cost.cost_estimation import detailed_bottom_up_cost_estimate

# Keep warnings visible, including the warning for zero outer thickness.

import time
time_start = time.time()

params = watts.Parameters()

def update_params(updates):
    params.update(updates)

# **************************************************************************************************************************
#                                                Sec. 0: Settings
# **************************************************************************************************************************
# Override the site-specific data paths with MOUSE_CROSS_SECTIONS and
# MOUSE_DEPLETION_CHAIN, or edit them below. Neutron AND photon data are needed.
# Despite its legacy parameter name, the chain must retain concrete activation
# products and decay-photon spectra; a fuel-only simplified chain may not work.
update_params({
    'plotting': "Y",  # "Y" or "N": Yes or No
    'cross_sections_xml_location': os.environ.get('MOUSE_CROSS_SECTIONS', '/projects/MRP_MOUSE/openmc_data/endfb-viii.0-hdf5/cross_sections.xml'), # on INL HPC
    'simplified_chain_thermal_xml': os.environ.get('MOUSE_DEPLETION_CHAIN', '/projects/MRP_MOUSE/openmc_data/chain_endf_b8.0.xml')       # on INL HPC
})

# **************************************************************************************************************************
#                                                Sec. 1: Materials
# **************************************************************************************************************************
update_params({
    'reactor type': "GCMR",  # LTMR or GCMR
    'TRISO Fueled': "Yes",
    'Fuel': 'UCO',
    'Enrichment': 0.1975,  # The enrichment is a fraction. It has to be between 0 and 1
    'UO2 atom fraction': 0.7,  # Mixing UO2 and UC by atom fraction
    'Radial Reflector': 'Graphite',
    'Axial Reflector': 'Graphite',
    'Matrix Material': 'Graphite',  # matrix material is the background material within the compact fuel element between TRISO particles
    'Moderator': 'Graphite',  # the moderator is outside the compact fuel region
    'Moderator Booster Materials': ['ZrH'],
    'Coolant': 'Helium',
    'Common Temperature': 850,  # Kelvins
    'Control Drum Absorber': 'B4C_enriched',  # The absorber material in the control drums
    'Control Drum Reflector': 'Graphite',  # The reflector material in the control drums
    'HX Material': 'SS316',
})

# **************************************************************************************************************************
#                                           Sec. 2: Geometry: Fuel Pins, Moderator Pins, Coolant, Hexagonal Lattice
# **************************************************************************************************************************

update_params({
    # fuel pin details
    'Fuel Pin Materials': ['UCO', 'buffer_graphite', 'PyC', 'SiC', 'PyC'],
    'Fuel Pin Radii': [0.0250, 0.0350, 0.0390, 0.0425, 0.0465],  # cm # https://art.inl.gov/NRC%20Training%202019/04_TRISO_Fuel.pdf
    'Compact Fuel Radius': 0.6225,  # cm # The radius of the area that is occupied by the TRISO particles (fuel compact/ fuel element)
    'Packing Fraction': 0.3,

    # Coolant channel and booster dimensions
    'Coolant Channel Radius': 0.35,  # cm
    'Moderator Booster Radii': [0.55],  # cm
    'Lattice Pitch': 2.25,
    'Assembly Rings': 6,
    'Core Rings': 5,
})
params['Assembly FTF'] = params['Lattice Pitch']*(params['Assembly Rings']-1)*np.sqrt(3)
# if unspecified, radial reflector thickness defaults to just cover the drums,
# and axial reflector thickness defaults to match the radial one
# params['Radial Reflector Thickness'] = 27.393 # cm # radial reflector
# params['Axial Reflector Thickness'] = params['Radial Reflector Thickness'] # cm
# params['Core Radius'] = params['Assembly FTF']*params['Core Rings'] +  params['Radial Reflector Thickness']
params['Active Height'] = 250

# **************************************************************************************************************************
#                                           Sec. 3: Control Drums
# **************************************************************************************************************************
update_params({
    #'Drum Radius': 9, # cm  # if unavailable, maximize the drum radius while preventing overlaps
    'Drum Absorber Thickness': 1, # cm
   # if unspecified, drum height defaults to active height + 2 * axial reflector thickness
    #'Drum Height': params['Active Height'] + 2*params['Axial Reflector Thickness'],
    })
calculate_drums_volumes_and_masses(params)
calculate_reflector_mass_GCMR(params)
calculate_moderator_mass_GCMR(params)

# **************************************************************************************************************************
#                                           Sec. 4: Overall System
# **************************************************************************************************************************
update_params({
    'Power MWt': 15,  # MWt
    'Thermal Efficiency': 0.4,
    'Heat Flux Criteria': 0.9,  # MW/m^2 (needs review)
    'Burnup Steps': [0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 20.0,
                     30.0, 40.0, 50.0, 60.0, 80.0, 100.0, 120.0]  # MWd_per_Kg
    })

params['Power MWe'] = params['Power MWt'] * params['Thermal Efficiency']
params['Heat Flux'] = calculate_heat_flux_TRISO(params) # MW/m^2

# **************************************************************************************************************************
#                                           Sec. 4a: Shielding inputs (before OpenMC)
# **************************************************************************************************************************
# Dynamic shielding estimates ONLY out-of-vessel thickness. In-vessel thickness
# remains a user input. The target is shutdown photon dose from activated concrete
# after irradiation, decay, and reactor removal; it is NOT operating external dose.
# Do not supply 'Out Of Vessel Shield Thickness', even as 0 or None: that is an
# input error in dynamic mode. The initial trial below is a separate search input.
# Both transport and mass use side shielding plus a bottom slab, with an open top.
update_params({
    'Dynamic Shielding Calculation': True,
    'Shielding Dose Limit': 0.5,  # mrem/h
    'Shielding Irradiation Years': 60.0,
    'Shielding Decay Days': 90.0,
    'Shielding Detector Distance': 30.0,  # cm above the pit opening
    'Shielding Detector Radius': 10.0,  # cm; dose is averaged over this sphere
    'Shielding Concrete Thickness': 200.0,  # cm
    'Shielding Concrete Activation Zone Boundaries': [5.0, 25.0],  # cm
    'Shielding Pit Clearance': 10.0,  # cm
    'Shielding Temperature': 300.0,  # K
    'Shielding Batches': 10,
    'Shielding Particles': 5000,
    'Shielding Photon Batches': 10,
    'Shielding Photon Particles': 50000,
    'Shielding Photon Relative Error Target': 0.30,
    'Shielding Photon Retry Multiplier': 4,
    'Shielding Photon Maximum Retries': 1,
    'Shielding Candidate Statistical Retry Multiplier': 4,
    'Shielding Candidate Statistical Maximum Retries': 1,
    'Shielding Initial Upper Thickness': 50.0,  # cm; starting trial, not a fixed thickness
    'Shielding Minimum Thickness': 0.0,  # cm
    'Shielding Maximum Thickness': 300.0,  # cm; exceeding this fails the case
    'Shielding Thickness Growth Factor': 1.5,
    'Shielding Thickness Tolerance': 10.0,  # cm; not an accuracy guarantee
    'Shielding Confirmation Increment': 5.0,  # cm; round fitted thickness upward
    'Shielding Maximum Search Iterations': 1,  # at most one midpoint refinement
    # Dose-point margin for the tail fit; not a confidence bound on thickness.
    'Shielding Extrapolation Confidence Multiplier': 1.645,
    'Shielding Working Directory': 'shielding_runs/GCMR',
})

update_params({
    'In Vessel Shield Thickness': 0,  # cm (no shield in vessel for GCMR)
    'In Vessel Shield Inner Radius': params['Core Radius'],
    'In Vessel Shield Material': 'B4C_natural',
    'Out Of Vessel Shield Material': 'WEP',
    'Out Of Vessel Shield Effective Density Factor': 0.5
})
params['In Vessel Shield Outer Radius'] = params['Core Radius'] + params['In Vessel Shield Thickness']

# **************************************************************************************************************************
#                                           Sec. 4b: Vessel inputs (before OpenMC)
# **************************************************************************************************************************
update_params({
    'Vessel Radius': params['Core Radius'] + params['In Vessel Shield Thickness'],
    'Vessel Thickness': 3,  # cm — ASME Sec III Div 1 thin-shell with 4 MPa He, R=60-100 cm, S=138 MPa SA-508 at 350°C, +3 mm corrosion (was 1, below ASME pressure-driven minimum)
    'Vessel Lower Plenum Height': 30,  # cm — GA MHTGR / HTR-PM-class flow distributor (was 2.848, unit-conv bug)
    'Vessel Upper Plenum Height': 47.152,       # cm — outlet plenum for hot-leg gas exit
    'Vessel Upper Gas Gap': 0,
    'Vessel Bottom Depth': 32.129,
    'Vessel Material': 'stainless_steel',
    # Guard vessel intentionally removed: He is inert, no chemical-leak hazard requiring secondary containment
    'Gap Between Vessel And Guard Vessel': 0,
    'Guard Vessel Thickness': 0,  # cm
    'Guard Vessel Material': 'low_alloy_steel',
    'Gap Between Guard Vessel And Cooling Vessel': 5,  # cm
    'Cooling Vessel Thickness': 0.5,  # cm
    'Cooling Vessel Material': 'stainless_steel',
    'Gap Between Cooling Vessel And Intake Vessel': 5,  # cm — Hejzlar & Buongiorno 2007 NED RVACS minimum (was 4)
    'Intake Vessel Thickness': 0.5,  # cm
    'Intake Vessel Material': 'stainless_steel'
})

# **************************************************************************************************************************
#                                           Sec. 5: Running OpenMC
# **************************************************************************************************************************

# --- Shutdown Margin (SDM) ---
# When True, an additional OpenMC simulation is run with all control drums rotated
# to the fully inserted (ARI - All Rods In) position. The SDM is then calculated
# as the difference in reactivity (in pcm) between the ARO and ARI configurations.
# A positive SDM means the reactor can be safely shut down with all drums inserted.
# Recommended: True for final design verification; can be set to False to save
# computation time during early design exploration.
# params['Shutdown Margin Calc'] = False  # True or False

# --- Isothermal Temperature Coefficient ---
# When True, two additional OpenMC simulations are run: one at 'Common Temperature'
# and one at 'Common Temperature' + 'Temperature Perturbation'. The temperature
# coefficient is then calculated in units of pcm/K.
# A negative coefficient indicates the reactor is self-stabilizing (desired behavior).
# Recommended: True for safety analysis; can be set to False to save computation time.
params['Isothermal Temperature Coefficients'] = True  # True or False

# --- Temperature Perturbation ---
# The temperature step (in Kelvin) used for the isothermal temperature coefficient calculation.
# Must be large enough to produce a keff difference above OpenMC Monte Carlo statistical
# noise, but small enough to stay in the linear reactivity regime.
# Typical range: 50–300 K. 100 K is chosen here as a balance between accuracy and
# avoiding nonlinear effects.
# Units: Kelvin
# This parameter is REQUIRED only when 'Isothermal Temperature Coefficients' is True.
params['Temperature Perturbation'] = 100  # K

heat_flux_monitor = monitor_heat_flux(params)
run_openmc(build_openmc_model_GCMR, heat_flux_monitor, params)
fuel_calculations(params)  # calculate the fuel mass and SWU

# **************************************************************************************************************************
#                                         Sec. 6: Primary Loop + Balance of Plant
# **************************************************************************************************************************
params.update({
    'Primary Loop Purification': True,
    'Secondary HX Mass': 0,
    'Compressor Pressure Ratio': 4,
    'Compressor Isentropic Efficiency': 0.8,
    'Primary Loop Count': 2,  # number of primary coolant loops in the plant
    'Primary Loop per loop load fraction': 0.5,  # each loop handles an equal share of the total load
    'Primary Loop Inlet Temperature': 300 + 273.15, # K
    'Primary Loop Outlet Temperature': 550 + 273.15, # K
    'Secondary Loop Inlet Temperature': 270 + 273.15, # K — cold-end PCHE pinch 30°C with 300°C primary inlet (was 290 -> 10°C pinch, below realistic PCHE design)
    'Secondary Loop Outlet Temperature': 500 + 273.15, # K,
    'Primary Loop Pressure Drop': 50e3,  # Pa — estimated assumption
})
params['Primary HX Mass'] = calculate_heat_exchanger_mass(params)  # Kg
# calculate coolant mass flow rate
mass_flow_rate(params)
compressor_power(params)

# Update BoP Parameters
params.update({
    'BoP Count': 2,  # number of BoP systems in the plant
    'BoP per loop load fraction': 0.5,  # each BoP handles an equal share of the total load
    })
params['BoP Power kWe'] = 1000 * params['Power MWe'] * params['BoP per loop load fraction']

# Integrated Heat Transfer Vessel
params.update({
    'Integrated Heat Transfer Vessel Thickness': 0, # cm
    'Integrated Heat Transfer Vessel Material': 'SA508',
})
GCMR_integrated_heat_transfer_vessel(params)

# **************************************************************************************************************************
#                                           Sec. 7: Shielding result
# **************************************************************************************************************************
# Dynamic results distinguish a direct tally from an extrapolated estimate.
# The fixed branch also works if you disable dynamic mode and supply thickness.
if params['Dynamic Shielding Calculation']:
    print(f"Estimated out-of-vessel shield thickness: {params['Out Of Vessel Shield Thickness']:.2f} cm")
    print(f"Shutdown dose estimate: {params['Estimated Shutdown Dose Rate (mrem/h)']:.5g} mrem/h")
    if params['Shielding Thickness Extrapolated']:
        print('Thickness is extrapolated; the dose criterion is estimated met, without a directly passing photon tally.')
    else:
        print('A statistically usable direct dose tally meets the configured criterion.')
    print(f"Detailed shielding results: {params['Shielding Calculation Directory']}")
else:
    print(f"User-defined out-of-vessel shield thickness: {params['Out Of Vessel Shield Thickness']:.2f} cm")

# **************************************************************************************************************************
#                                           Sec. 8: Vessels and shielding masses
# **************************************************************************************************************************

vessels_specs(params)
calculate_shielding_masses(params)

# **************************************************************************************************************************
#                                           Sec. 9 : Operation
# **************************************************************************************************************************
update_params({
    'Operation Mode': "Remotely Monitored",
    # Number of concurrent on-site operators per shift. On-Site Staffed means these positions are staffed 24/7;
    # Remotely Monitored means they are present only for refueling and startup after refueling or emergency shutdowns.
    'Number of On-Site Operators per Shift': 2,
    'Levelization Period': 60,  # years
    'Refueling Period': 7,
    'Emergency Shutdowns Per Year': 0.2,
    'Startup Duration after Refueling': 2,
    'Startup Duration after Emergency Shutdown': 14,
    'Reactors Monitored Per Operator': 10,
    'Security Staff Per Shift': 1
})

# Based on https://digital.library.unt.edu/ark:/67531/metadc893980/m2/1/high_res_d/919556.pdf (tables 17 and 18):
# Estimated helium mass per MWt is 3.3 kg/MWt.
params['Onsite Coolant Inventory'] = 3.3 * params['Power MWt']  # kg
# According to https://www.nationalacademies.org/read/12844/chapter/6#69, the helium loss rate is 10% per year,
# so 1/10 of the initial inventory is replenished annually.
# Without purification, helium needs to be replaced more frequently.
params['Replacement Coolant Inventory'] = params['Onsite Coolant Inventory'] / 10
params['Annual Coolant Supply Frequency'] = 1 if params['Primary Loop Purification'] else 6

total_refueling_period = params['Fuel Lifetime'] + params['Refueling Period'] + params['Startup Duration after Refueling'] # days
total_refueling_period_yr = total_refueling_period/365
params['A75: Outer Vessel Structure Replacement Period (years)'] = 20
params['A75: Inner Vessel Structure Replacement Period (cycles)'] = np.floor(10/total_refueling_period_yr)
params['A75: Reflector Replacement Period (cycles)']     = np.floor(10/total_refueling_period_yr)
params['A75: Reactor Control Devices Replacement Period (cycles)'] = np.floor(10/total_refueling_period_yr)
params['A75: Moderator Booster Replacement Period (cycles)'] = 1
params['A75: Moderator Replacement Period (cycles)'] = 1
params['Maintenance to Direct Cost Ratio']                = 0.015
params['A78: CAPEX to Decommissioning Cost Ratio'] = 0.15

# **************************************************************************************************************************
#                                           Sec. 10 : Economic Parameters
# **************************************************************************************************************************
update_params({
    'Land Area': 18,  # acres
    'Escalation Year': 2025,
    'Excavation Volume': 412.605,  # m^3
    'Reactor Building Slab Roof Volume': (9750*6502.4*1500)/1e9,  # m^3
    'Reactor Building Basement Volume': (9750*6502.4*1500)/1e9,  # m^3
    'Reactor Building Exterior Walls Volume': ((2*9750*3500*1500)+(3502.4*3500*(1500+750)))/1e9,  # m^3
    'Reactor Building Superstructure Area': ((2*3500*3500)+(2*7500*3500))/1e6, # m^2
    'Integrated Heat Exchanger Building Slab Roof Volume': 0,  # m^3
    'Integrated Heat Exchanger Building Basement Volume': 0,  # m^3
    'Integrated Heat Exchanger Building Exterior Walls Volume': 0,  # m^3
    'Integrated Heat Exchanger Building Superstructure Area': 0, # m^2
    'Turbine Building Slab Roof Volume': (12192*2438*200)/1e9,  # m^3
    'Turbine Building Basement Volume': (12192*2438*200)/1e9,  # m^3
    'Turbine Building Exterior Walls Volume': ((12192*2496*200)+(2038*2496*200))*2/1e9,  # m^3
    'Control Building Slab Roof Volume': (12192*2438*200)/1e9,  # m^3
    'Control Building Basement Volume': (12192*2438*200)/1e9,  # m^3
    'Control Building Exterior Walls Volume': ((12192*2496*200)+(2038*2496*200))*2/1e9,  # m^3
    'Manipulator Building Slab Roof Volume': (4876.8*2438.4*400)/1e9, # m^3
    'Manipulator Building Basement Volume': (4876.8*2438.4*1500)/1e9, # m^3
    'Manipulator Building Exterior Walls Volume': ((4876.8*4445*400)+(2038.4*4445*400*2))/1e9, # m^3
    'Refueling Building Slab Roof Volume': 0,  # m^3
    'Refueling Building Basement Volume': 0,  # m^3
    'Refueling Building Exterior Walls Volume': 0,  # m^3
    'Spent Fuel Building Slab Roof Volume': 0,  # m^3
    'Spent Fuel Building Basement Volume': 0,  # m^3
    'Spent Fuel Building Exterior Walls Volume': 0,  # m^3
    'Emergency Building Slab Roof Volume': 0,  # m^3
    'Emergency Building Basement Volume': 0,  # m^3
    'Emergency Building Exterior Walls Volume': 0,  # m^3
    'Storage Building Slab Roof Volume': (8400*3500*400)/1e9, # m^3
    'Storage Building Basement Volume': (8400*3500*400)/1e9, # m^3
    'Storage Building Exterior Walls Volume': ((8400*2700*400)+(3100*2700*400*2))/1e9, # m^3
    'Radwaste Building Slab Roof Volume': 0,  # m^3
    'Radwaste Building Basement Volume': 0,  # m^3
    'Radwaste Building Exterior Walls Volume': 0,  # m^3,
    'Interest Rate': 0.07,
    'Discount Rate': 0.07,
    'Construction Duration': 12,  # months
    'Debt To Equity Ratio': 1,
    'Annual Return': 0.0475,
    'NOAK Unit Number': 100,
})

# --- PTC (Production Tax Credit) ---
# The PTC is a per-MWh credit earned for every MWh of electricity produced and sold
# during the credit period. Under the IRA (Section 45Y), advanced nuclear facilities
# placed in service after Dec 31, 2024 may qualify for the Clean Electricity PTC.
# Note: ITC and PTC are mutually exclusive — only one can be selected per project.

# Base credit rate ($/MWh):
#   - $3/MWh  if prevailing wage requirements are NOT met
#   - $15/MWh if prevailing wage + apprenticeship requirements ARE met (5x multiplier)
# Assumed here: $15/MWh (prevailing wage requirements met)
# Units: $/MWh
# params['PTC credit value'] = 15.0  # $/MWh

# Duration of the PTC credit period.
# Under the IRA Section 45Y, the credit is available for 10 years after the facility
# is placed in service.
# Units: years
# Typical value: 10 years
# params['PTC credit period'] = 10  # years

# --- PTC Bonus Multipliers (optional, stackable) ---
# Under the IRA, additional bonus credits can be stacked on top of the base PTC
# if the project meets certain criteria. Each bonus is expressed as a fraction
# added to the base multiplier of 1.0.
# - domestic_content_bonus: +10% if the facility uses US-made iron, steel, and
#   manufactured products (Section 45Y domestic content adder)
#   Typical value: 0.10 (10%)
# - energy_community_bonus: +10% if the facility is sited in an "energy community"
#   (areas affected by coal plant closures or fossil fuel employment decline)
#   Typical value: 0.10 (10%)
# To disable bonuses, set both to 0.0 or remove them entirely.
# params['domestic_content_bonus'] = 0.10   # fraction — assumes domestic content standard is met
# params['energy_community_bonus'] = 0.10   # fraction — assumes facility is in an energy community

# --- Corporate Tax Rate ---
# The US federal corporate tax rate used to gross up the PTC tax credit to its
# before-tax revenue equivalent in the LCOE calculation. Since MOUSE uses a
# before-tax LCOE, the PTC must be converted to a before-tax equivalent.
# The current US federal corporate tax rate is 21% (as of 2024).
# Municipal utilities and non-profit cooperatives may use 0.0 (tax-exempt).
# Units: fraction (e.g. 0.21 for 21%)
# Typical values: 0.21 (federal only), 0.27 (federal + average state)
# params['Tax Rate'] = 0.21  # fraction

# --- IRA Sunset: Number of Units Claiming ITC/PTC ---
# Caps how many units in the deployment sequence may avail the credit. A unit
# is eligible only if its position is <= this cutoff. FOAK = unit 1; the NOAK
# column = unit 'NOAK Unit Number'. When a unit is past the cutoff, the
# ITC/PTC-adjusted outputs fall back to the un-subsidized values, producing
# a step in the LCOE-vs-deployment-scale curve at the sunset point.
# Only applies when ITC or PTC is enabled above. Defaults to effectively
# infinite when omitted (every unit claims the credit).
# params['Number of Units Claiming ITC/PTC'] = 10

# **************************************************************************************************************************
#                                           Sec. 11: Post Processing
# **************************************************************************************************************************
params['Number of Samples'] = 100  # number of samples for cost uncertainty analysis
# Estimate costs using the cost database file and save the output to an Excel file
estimate = detailed_bottom_up_cost_estimate('cost/Cost_Database.xlsx')
elapsed_time = (time.time() - time_start) / 60  # calculate execution time
print('Execution time:', np.round(elapsed_time, 1), 'minutes')
