# Examples

These examples help you learn how to use **MOUSE**:

## Examples to calculate bottom-up cost estimates for different reactor types
* [watts_exec_LTMR.py](./watts_exec_LTMR.py): Cost estimate for a liquid metal microreactor  
* [watts_exec_GCMR_Design_A.py](./watts_exec_GCMR_Design_A.py): Cost estimate for a gas-cooled microreactor  
* [watts_exec_GCMR_Design_B.py](./watts_exec_GCMR_Design_B.py): Cost estimate for an alternative design of a gas-cooled microreactor  
* [watts_exec_HPMR.py](./watts_exec_HPMR.py): Cost estimate for a heat-pipe microreactor  

## Examples for parametric studies
* [watts_exec_LTMR_UO2_vs_TRIGA.py](./watts_exec_LTMR_UO2_vs_TRIGA.py): The impact of changing the fuel (UO₂ vs. UZrH) on cost  
* [watts_GCMR_packing_fraction.py](./watts_GCMR_packing_fraction.py): The impact of changing the TRISO particle packing fraction on cost  

## Examples with dynamic out-of-vessel shielding

These retain the reactor and economic inputs of their fixed-thickness counterparts:

* [watts_exec_LTMR_dynamic_shielding.py](./watts_exec_LTMR_dynamic_shielding.py)
* [watts_exec_GCMR_Design_A_dynamic_shielding.py](./watts_exec_GCMR_Design_A_dynamic_shielding.py)
* [watts_exec_HPMR_dynamic_shielding.py](./watts_exec_HPMR_dynamic_shielding.py)

Dynamic mode estimates only the outer thickness using shutdown dose from
activated concrete; in-vessel thickness remains supplied. Omit the outer
thickness input entirely when enabling dynamic mode. Both modes use side and
bottom shielding with an open top.

See [the shielding guide](../docs/dynamic_shielding.md) for run commands, nuclear
data requirements, zero-thickness warnings, extrapolation flags, and outputs.
The new examples allow data-path overrides through `MOUSE_CROSS_SECTIONS` and
`MOUSE_DEPLETION_CHAIN`.
