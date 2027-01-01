---
methods:
- id: co2-budget
  role: how the emissions target enters the model and what the shipped default already
    caps — the consultant settles emissions_target against this card, never a share
- id: price-formation
  role: 'the substrate every revenue number sits on: fine-resolution solve with a
    declared VOLL ceiling, so prices and spreads are chosen system properties, not
    solver artefacts'
- id: storage-economics
  role: 'explains the measures of a storage business case (revenue, cost recovery,
    cycles, capture and charge price, spread) and does not run in the app: no table
    per unit is made'
- id: single-asset-cba
  role: 'a pre-scoped unit: PINT a fixed-size bus + store + charger + discharger composite
    against the fixed reference — B1 is its system value, not its merchant revenue'
- id: multi-scenario
  role: 'revenue cannibalisation: one run per VRE-share, CO2 or battery cost variant,
    with prices and built storage compared in the app — how the spread moves as the
    system decarbonises'
- id: existing-fleet
  role: 'which storage is already there: electricity.estimate_battery_capacities attaches
    the powerplantmatching battery fleet as fixed units, and the PHS/hydro fleet is
    always ingested'
- id: pathway-myopic
  role: 'the timing dimension: when storage gets built and how its value shifts horizon
    by horizon as VRE shares rise and thermal plant retires'
defaults:
- aspect: endogenous-duration
  is: 'battery and H2 enter as Store + charger/discharger Links at every bus (electricity.extendable_carriers.Store:
    [battery, H2]); energy and power are separate variables and the duration falls
    out of the solve'
  note: a fixed-duration question (how much 4 h storage) moves the token to extendable_carriers.StorageUnit
    with electricity.max_hours — the carrier cards hold the levers.
- aspect: cyclic-soc
  is: every Store and StorageUnit is cyclic (e_cyclic / cyclic_state_of_charge) over
    the single weather year
  note: rolling_horizon is the only config surface that changes it (cyclic off, initial
    zero).
- aspect: no-degradation
  is: no cycle limits, degradation or state-of-charge-dependent behaviour anywhere
  note: an out-of-reach custom constraint in extra_functionality; add_battery_constraints
    is the pattern.
---

## Approach

Sizing runs in the app; of the business case, prices and system value do, a table per storage unit does not. Sizing: the electricity workflow builds battery and H2 as Store + charger/discharger Links at every bus (electricity.extendable_carriers.Store defaults to [battery, H2]), so power and energy are independent decisions and the duration is a RESULT, not an input; add_battery_constraints couples the battery charger and discharger; the StorageUnit path with electricity.max_hours (6 h battery, 168 h H2, and the wired iron-air/pair/lair/vanadium tokens) is the fixed-duration alternative; the sector chain adds cavern-priced, potential-capped seasonal H2 stores with fuel-cell and turbine re-electrification, home batteries, EV batteries and water tanks and pits. The settled sector baselines carry the utility battery Store and links at every AC bus (5-node 168h and 2-node 3h fixtures verified 2026-09-10 at the previous anchor). Business case: the price-formation method gives bounded prices, the price at a store's own bus is the value of its stored energy (batteries and hydrogen built as Store plus links), solve_operations_network re-dispatches the solved network at fixed capacities for market-comparable prices, and a pre-scoped unit is a single-asset-cba composite (bus + store + two links) whose B1 is its system value. No table per unit (revenue, cost recovery, cycles) is made: storage-economics explains these measures and does not run, so do not promise one. By the LP zero-profit identity a freely built asset recovers its cost at about 1, so cost recovery of storage the model built itself is not a finding.

## Trade-offs

- coarsening past the shortest duration deletes it from the optimum — on the 168h fixture no battery is built and the cycle numbers are meaningless; size and value storage on the 3h fixture (config.de1.yaml) or finer, never on a weekly rung, and pay with nodes instead
- cyclic state of charge over one weather year is an accounting fiction for seasonal stores (it pays for a full annual cycle); free endpoints understate the volume; an inter-annual question buys a weather-year ensemble, not one cyclic year
- a storage answer belongs to its flexibility assumption — removing DSM and V2G raised stationary battery capacity 61% in the same model; the EV and DSM settings are a scenario axis to run, and to report beside the capacities

## Limitations

- unintended storage cycling: the LP charges and discharges in the same snapshot when the round trip is free; noisy_costs (~1e-2 EUR/MWh) is two orders below the 0.5 EUR/MWh Parzen recommends — add a variable cost and count simultaneous charge and discharge snapshots before quoting utilisation
- the 6 h / 168 h StorageUnit durations are the shipped config, not a finding — duration is only a result in the Store + Links form
- energy arbitrage is the only revenue stream: no capacity market, no aFRR/FCR or sub-hourly products, no imbalance settlement — read any revenue derived from the prices as the long-run energy-value share of a stack, a lower bound on a merchant case
- the storage duals (mu_energy_balance) are not written: they need solving.options.assign_all_duals, which the app refuses because it is not in the workflow's config schema — for batteries and hydrogen read the price at the store's own bus instead; pumped hydro and reservoirs have no such bus
- the newer chemistry tokens (lfp, vanadium, pair, lair) have an uncoupled, zero-cost discharger in the Store form — audit their duration results
- "storage TWh" is ill-defined across a sector-coupled network (EV batteries, water tanks, gas and H2 stores, indirect storage in MW of electrolyser) — enumerate the carriers the number covers
- market-visible capacity is not nameplate: GB units split between wholesale and balancing, so an operations study of the real fleet needs the contracted share
