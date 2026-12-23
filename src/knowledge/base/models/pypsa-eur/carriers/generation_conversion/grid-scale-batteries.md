---
out_of_box:
  provenance: scripts/add_electricity.py:STORE_LOOKUP; scripts/add_electricity.py:attach_stores;
    scripts/add_electricity.py:attach_storageunits; scripts/add_electricity.py:get_available_storage_carriers;
    scripts/add_electricity.py:attach_existing_batteries; scripts/add_electricity.py:SECTOR_CARRIERS;
    scripts/process_cost_data.py:costs_for_storage; scripts/solve_network.py:add_battery_constraints
levers:
- key: electricity.extendable_carriers.Store
  effect: Tokens built as Bus + Store + charger and discharger Links at every bus, so energy
    and power are sized apart and the duration is a result. A new list replaces the old one.
  default: '[battery, H2]'
  provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_stores
- key: electricity.extendable_carriers.StorageUnit
  effect: Tokens built as one extendable StorageUnit per bus with the fixed duration of
    electricity.max_hours (one investment variable, power).
  default: '[]'
  provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_storageunits
- key: electricity.max_hours
  effect: Hours per token for the StorageUnit form, and the hours that build each token's
    combined cost row (max_hours x store + charger + discharger). A key with no STORE_LOOKUP
    entry crashes process_cost_data.
  default: '{battery: 6, li-ion: 6, lfp: 6, vanadium: 10, lair: 12, pair: 24, iron-air:
    100, H2: 168}'
  provenance: config/config.default.yaml:max_hours; scripts/process_cost_data.py:costs_for_storage
- key: electricity.estimate_battery_capacities
  effect: true attaches the plant list's Battery rows as fixed StorageUnits per bus (carrier
    battery, duration from the data), named <bus> battery. That is also the name of the
    battery Store's bus, and compose_network refuses a name held by two component types,
    so the network builds only with battery in neither extendable_carriers list.
  default: 'false'
  provenance: config/config.default.yaml:estimate_battery_capacities; scripts/add_electricity.py:attach_existing_batteries
- key: electricity.custom_powerplants
  effect: true adds every row of data/custom_powerplants.csv, a query string the rows it
    selects; a Battery row is a battery unit only through estimate_battery_capacities
    (see that key for when the network builds).
  default: 'false'
  provenance: config/config.default.yaml:custom_powerplants; scripts/build_powerplants.py:add_custom_powerplants
- key: costs.overwrites
  effect: 'Cost-table overrides {attribute: {technology row: value}}. investment, FOM,
    lifetime and efficiency act before the combined StorageUnit row is built, so it follows;
    capital_cost acts after it. Deprecated, still applied.'
  default: '{}'
  provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
- key: costs.custom_cost_fn
  effect: CSV of overrides (planning_horizon, technology, parameter, value, unit); a technology
    missing from the cost table is added, before annuities and the storage rows.
  default: data/custom_costs.csv
  provenance: config/config.default.yaml:custom_cost_fn; scripts/process_cost_data.py:overwrite_costs
- key: sector.electricity_distribution_grid
  effect: 'Sector runs only: true adds a low-voltage bus per node and with it a home battery
    Store and charger/discharger; there is no separate home-battery switch.'
  default: 'true'
  provenance: config/config.default.yaml:electricity_distribution_grid; scripts/prepare_sector_network.py:insert_electricity_distribution_grid
boundary:
# --- the reference ---
- variant: what nwe-power-50 has
  how: config
  note: 'Store [battery, H2] extendable at all 50 buses, no StorageUnit token, existing
    batteries not attached (estimate_battery_capacities false). The solved 2030 network
    builds about 0.22 GW / 1.1 GWh of battery and almost no H2 (0.06 GWh); its StorageUnits
    are PHS and reservoir hydro from the plant list (pumped-hydro-storage card)'
# --- duration ---
- variant: fixed-duration storage (a StorageUnit with set hours), e.g. 4-hour batteries
    only
  how: config
  config:
    electricity.extendable_carriers.Store: [H2]
    electricity.extendable_carriers.StorageUnit: [<token>]
    electricity.max_hours.<token>: <hours>
  note: 'Tested on nwe-power-50 (2026-12-09, battery 4 h): 50 battery storage units
    with max_hours 4 and no battery stores; the solve builds 0.27 GW / 1.1 GWh, the
    same energy as the reference''s free-duration store, system cost unchanged (40.8
    bn EUR/a): this run barely uses storage. For 4-hour batteries: StorageUnit [battery], max_hours.battery 4, Store [H2].
    Lists replace, not append: write the full list; taking the token out of Store avoids
    building it twice. Never leave Store empty: a network with no Store at all fails
    the solve at this pin (solve_network.py add_TES_energy_to_power_ratio_constraints
    reads n.stores.index.str, which breaks on an empty index; seen 2026-12-09). Duration
    is then an input, never optimised'
- variant: endogenous duration for a token (Store and links)
  how: config
  config:
    electricity.extendable_carriers.Store: [battery, H2, <token>]
  note: 'The default list plus the token. Only links named battery charger/discharger
    are tied (charger = discharger x efficiency). li-ion, lfp, vanadium and pair put the
    whole bicharger cost on the charger, so their discharger is free and unbounded; iron-air''s
    charge and discharge rows cost 0, so its power is free. lair prices both links. Prefer
    the StorageUnit form for the others, or tie the links (code edit below)'
- variant: a 100-hour iron-air option
  how: config
  config:
    electricity.extendable_carriers.StorageUnit: [iron-air]
  note: 'Tested on nwe-power-50 (2026-12-09): 50 iron-air units with max_hours 166.7,
    none built at 2030 costs (system cost unchanged): to see it used, pair it with
    a cost sensitivity or a firm-capacity question. max_hours.iron-air is 100 h at rated output (the token is on a dispatched basis):
    the unit''s max_hours is 100 / discharge efficiency (100 / 0.60 = 167 h of stored energy
    on 2030 costs) and its cost 100 x the store row. Battery and H2 stay as Stores. Set
    max_hours.iron-air for another duration'
- variant: a minimum duration or duration band on storage builds
  how: edit
  edit:
    file: scripts/solve_network.py
    place: extra_functionality
  note: a constraint tying Store e_nom to the discharger p_nom; add_TES_energy_to_power_ratio_constraints
    is the pattern
# --- out ---
- variant: no hydrogen storage in a power-only run
  how: config
  config:
    electricity.extendable_carriers.Store: [battery]
  note: 'Tested on nwe-power-50 (2026-12-09): 0 H2 buses, stores and links (50, 50
    and 100 in the reference) on the composed network. Removes the H2 bus, store, electrolysis
    and fuel-cell links at every bus; the battery stores keep the solve working'
- variant: no new storage at all
  how: out_of_reach
  note: 'Store [] with StorageUnit [] leaves no Store in the network, and the solve fails
    at this pin (solve_network.py add_TES_energy_to_power_ratio_constraints breaks on
    an empty store index). PHS and hydro stay in any case (pumped-hydro-storage card)'
  nearest: 'StorageUnit [] with Store [H2]: no battery, only the hydrogen store, which
    nwe-power-50 hardly builds (0.06 GWh)'
# --- costs ---
- variant: storage cost or efficiency assumptions
  how: config
  config:
    costs.overwrites.<attribute>.<technology row>: <value>
  note: 'Rows per token in the table below (e.g. investment of battery storage in EUR/MWh,
    of battery inverter in EUR/MW; efficiency of Liquid-Air-discharger). The efficiency
    on the battery inverter row is that of a full cycle (0.96): charger and discharger each
    get its square root (tested on nwe-power-50, 2026-12-23: 0.8 on the row gives 0.894 on
    each of the 100 links). The combined StorageUnit
    row follows investment, FOM, lifetime and efficiency; a capital_cost overwrite on a
    store row does not reach it. A deprecation warning is expected'
- variant: storage costs by year from a file
  how: edit
  edit:
    file: data/custom_costs.csv
    place: planning_horizon,technology,parameter,value,unit,source,further description
  note: one row per planning_horizon (or all), technology, parameter, value, unit; same
    rows as above, without the warning
# --- existing fleet ---
- variant: include the existing battery fleet
  how: config
  config:
    electricity.estimate_battery_capacities: true
    electricity.extendable_carriers.Store: [H2]
  note: 'Tested on nwe-power-50 (2026-12-23, network built, not solved): 47 fixed battery
    units, 13.9 GW, no battery store, charger or discharger left, the 50 hydrogen stores
    unchanged. The fleet comes in place of new battery builds, not beside them: with battery
    in extendable_carriers.Store (the default) the network does not build (the units and
    the battery Store''s buses are both named <bus> battery), and with StorageUnit [battery]
    the existing units are skipped with a warning. nwe-power-50''s plant list holds 4,020
    Battery rows, 13.9 GW (GB 7.3, DE 3.9, IE 0.8, FR 0.7), median 1.5 h. They join per
    bus as fixed StorageUnits (47 units; capacity-weighted hours, gaps median-filled)
    and are not retired by age. The fleet beside batteries the model may build has no
    entry here: it is an edit that adds the units under names of their own'
- variant: one battery unit at a place
  how: edit
  edit:
    file: scripts/add_electricity.py
    place: main
  note: 'No recipe: use the general method. A unit of set size is one StorageUnit on
    the region''s bus (p_nom in MW, max_hours), beside whatever the model may build there.
    Its name must not be <bus> battery, which the battery Store''s bus holds. Cost and
    efficiency come from the cost rows battery inverter and battery storage, as attach_existing_batteries
    and attach_storageunits read them. The custom power-plant table is not a way in:
    its Battery rows reach the network only through estimate_battery_capacities (the
    entry above)'
# --- new technologies ---
- variant: a chemistry without its own token, by re-costing a wired one (sodium-ion on
    lfp, gravity on pair)
  how: config
  config:
    electricity.extendable_carriers.StorageUnit: [<token>]
    electricity.max_hours.<token>: <hours>
    costs.overwrites.investment.<technology row>: <value>
  note: the proxy token's own technology leaves the run; set efficiency and lifetime on
    its rows too
- variant: a new storage token whose cost rows exist (gravity, nickel-zinc)
  how: edit
  edit:
    file: scripts/add_electricity.py
    place: STORE_LOOKUP
  config:
    electricity.max_hours.<token>: <hours>
    electricity.extendable_carriers.StorageUnit: [<token>]
  note: 'Add {store: <row>, bicharger: <row>} under the new token. Rows shipped but unused:
    Gravity-Brick-store/-bicharger, Gravity-Water-Aboveground-*, Gravity-Water-Underground-*,
    Ni-Zn-store/-bicharger. The STORE_LOOKUP entry and the max_hours key go together'
- variant: a new storage token without cost rows (sodium-ion, zinc-bromine and other flow
    chemistries)
  how: edit
  edit:
  - file: scripts/add_electricity.py
    place: STORE_LOOKUP
  - file: data/custom_costs.csv
    place: planning_horizon,technology,parameter,value,unit,source,further description
  config:
    electricity.max_hours.<token>: <hours>
    electricity.extendable_carriers.StorageUnit: [<token>]
  note: new store and bicharger rows (investment, FOM, lifetime, efficiency) are added
    to the cost table before annuities, so they work like shipped rows
- variant: tie charger and discharger sizing for another token
  how: edit
  edit:
    file: scripts/solve_network.py
    place: add_battery_constraints
  note: the name filter matches only battery charger/discharger; widen it to the token's
    links
- variant: a regional potential cap on a storage (CAES caverns, gravity shafts)
  how: edit
  edit:
    file: scripts/add_electricity.py
    place: attach_stores
  note: no cavern or shaft dataset ships; supply a table per region and set e_nom_max
    on the Store (a StorageUnit has none). The H2 salt-cavern chain (build_salt_cavern_potentials,
    add_h2_gas_infrastructure) is the pattern
# --- sector runs ---
- variant: storage in a sector run
  how: config
  note: 'Sector runs drop only SECTOR_CARRIERS from the extendable lists, and of the storage
    tokens only H2: battery and any token added (vanadium, iron-air, lair, pair, lfp) stay
    at the AC buses. Hydrogen comes from the sector chain (hydrogen-storage-salt-caverns
    card); home batteries come with sector.electricity_distribution_grid, EV batteries with
    land transport'
- variant: battery vintages in a myopic sector run
  how: edit
  edit:
    file: scripts/add_existing_baseyear.py
    place: fueltype_to_drop
  note: Battery is on the drop list there; map it to a carrier and attach it instead
# --- not here ---
- variant: degradation, cycle limits, state-of-charge dependent efficiency or rates, diabatic
    CAES with gas firing, liquid-air cold recycling, discrete gravity masses
  how: out_of_reach
  nearest: fixed-duration storage with re-costed efficiency and lifetime (costs.overwrites)
  note: no hook; a custom constraint in solve_network extra_functionality
where:
- change: token wiring, Store and StorageUnit creation, existing batteries
  anchor: scripts/add_electricity.py STORE_LOOKUP, attach_stores, attach_storageunits,
    attach_existing_batteries (rule compose_network)
  provenance: scripts/add_electricity.py:STORE_LOOKUP; scripts/add_electricity.py:attach_storageunits;
    scripts/add_electricity.py:attach_existing_batteries
- change: combined StorageUnit cost rows and cost overrides
  anchor: scripts/process_cost_data.py prepare_costs (costs_for_storage), overwrite_costs
  provenance: scripts/process_cost_data.py:costs_for_storage; scripts/process_cost_data.py:overwrite_costs
- change: charger = discharger coupling and custom storage constraints
  anchor: scripts/solve_network.py add_battery_constraints, extra_functionality
  provenance: scripts/solve_network.py:add_battery_constraints; scripts/solve_network.py:extra_functionality
- change: custom battery units
  anchor: scripts/build_powerplants.py add_custom_powerplants (rule build_powerplants)
  provenance: scripts/build_powerplants.py:add_custom_powerplants
- change: sector runs (dropped tokens, home batteries, brownfield drop list)
  anchor: scripts/add_electricity.py SECTOR_CARRIERS; scripts/prepare_sector_network.py
    insert_electricity_distribution_grid; scripts/add_existing_baseyear.py
  provenance: scripts/add_electricity.py:SECTOR_CARRIERS; scripts/prepare_sector_network.py:insert_electricity_distribution_grid;
    scripts/add_existing_baseyear.py:fueltype_to_drop
- change: template for potential-capped stores
  anchor: scripts/build_salt_cavern_potentials.py; scripts/prepare_sector_network.py add_h2_gas_infrastructure
  provenance: scripts/build_salt_cavern_potentials.py:salt_cavern_potential_by_region;
    scripts/prepare_sector_network.py:add_h2_gas_infrastructure
asserts:
- name: fixed-duration
  variant: fixed-duration storage (a StorageUnit with set hours), e.g. 4-hour batteries
    only
  check: set(n.storage_units.loc[(n.storage_units.carrier == '<token>') & n.storage_units.p_nom_extendable,
    'max_hours']) == {<hours>}
  stage: prepared
  note: e.g. 'battery' and 4; false on the reference, which has no battery StorageUnit;
    for iron-air the hours are divided by the discharge efficiency
- name: no-h2-store
  variant: no hydrogen storage in a power-only run
  check: not (n.stores.carrier == 'H2').any()
  stage: prepared
  note: false on the reference, which has an H2 Store at every bus
- name: existing-batteries-attached
  variant: include the existing battery fleet
  check: n.storage_units.loc[(n.storage_units.carrier == 'battery') & ~n.storage_units.p_nom_extendable,
    'p_nom'].sum() > 0
  stage: prepared
data_dependencies:
- input: technology-data rows for every token (battery storage, battery inverter, Lithium-Ion-LFP-*,
    Vanadium-Redox-Flow-*, Liquid-Air-*, Compressed-Air-Adiabatic-*, iron-air battery
    (+ charge, discharge), hydrogen storage underground, electrolysis, fuel cell, home
    battery storage/inverter)
  required_for: all storage tokens
  availability: exists by default (retrieve_costs, rule process_cost_data)
- input: Gravity-* and Ni-Zn-* store/bicharger rows
  required_for: a new gravity or nickel-zinc token
  availability: in the cost table, unused at this ref
- input: sodium-ion or other flow-chemistry cost rows
  required_for: a new token without rows
  availability: absent; user-authored rows in data/custom_costs.csv
- input: powerplantmatching Battery rows (Capacity, Duration); data/custom_powerplants.csv
  required_for: existing fleet, one unit at a place
  availability: retrieved by the workflow; custom rows are the user's
- input: CAES cavern or gravity shaft potentials per region
  required_for: a regional potential cap
  availability: absent; the H2 salt-cavern data covers hydrogen only
---

## Approach

Electricity storage is one menu of tokens. STORE_LOOKUP in scripts/add_electricity.py maps each token to cost-table rows; electricity.max_hours gives its fixed duration. A token in electricity.extendable_carriers.Store becomes Bus + Store + charger and discharger Links at every bus (duration a result); in .StorageUnit one extendable StorageUnit per bus of max_hours hours, priced by a combined row max_hours x store + charger + discharger. A token in neither list is not built. Efficiencies and combined costs below are nwe-power-50's 2030 cost table.

| token | stands for | cost rows (store; charger / discharger) | efficiency in / out | hours | StorageUnit kEUR/MW/a |
| --- | --- | --- | --- | --- | --- |
| battery | lithium-ion utility battery (default in Store) | battery storage; battery inverter both ways | 0.98 / 0.98 (square root of 0.96) | 6 | 129 |
| li-ion | alias of battery, same rows | as battery | as battery | 6 | 129 |
| lfp | lithium iron phosphate | Lithium-Ion-LFP-store; -bicharger | 0.92 / 0.92 | 6 | 203 |
| vanadium | vanadium redox flow battery | Vanadium-Redox-Flow-store; -bicharger | 0.81 / 0.81 | 10 | 441 |
| lair | liquid air (LAES) | Liquid-Air-store; -charger / -discharger | 0.99 / 0.55 | 12 | 276 |
| pair | adiabatic compressed air (CAES) | Compressed-Air-Adiabatic-store; -bicharger | 0.72 / 0.72 | 24 | 108 |
| iron-air | iron-air, multi-day | iron-air battery; iron-air battery charge / discharge | 0.71 / 0.60 | 100 at rated output | 233 |
| H2 | hydrogen: electrolysis, store at underground cost, fuel cell (default in Store) | hydrogen storage underground; electrolysis / fuel cell | 0.62 / 0.50 | 168 | 551 |

A bicharger token applies its efficiency on both charge and discharge (pair round trip 0.52); battery and li-ion take the square root. Two more tokens exist for the Store list only (no max_hours): H2 tank (hydrogen storage tank type 1 including compressor) and home battery. Sodium-ion and gravity storage have no token; the gravity and nickel-zinc rows ship unused. An unknown token in a list is skipped with a warning.

nwe-power-50 builds battery and H2 as Stores, no StorageUnit token. The existing battery fleet is in its plant list but not attached. Pumped hydro is its own card (pumped-hydro-storage); seasonal hydrogen in sector runs is hydrogen-storage-salt-caverns, heat storage thermal-storage and aquifer-thermal-storage, the 240 h geothermal reservoir enhanced-geothermal.

## Mechanism

rule process_cost_data (prepare_costs) builds one combined row per electricity.max_hours key through STORE_LOOKUP. In rule compose_network, add_electricity filters the lists through get_available_storage_carriers, then attach_storageunits, attach_stores and, with estimate_battery_capacities, attach_existing_batteries. In sector runs it first drops SECTOR_CARRIERS (H2 among storage) and prepare_sector_network adds home batteries, EV batteries and the hydrogen chain. rule solve_network calls add_battery_constraints in extra_functionality on every run.

## Not covered

Only the battery charger and discharger are tied. In the Store form the li-ion, lfp, vanadium and pair dischargers are free and unconstrained, and iron-air's charger and discharger carry zero cost and are sized independently with no coupling constraint, so its power is free; lair prices both links but nothing ties them. Every token except battery and H2 is off in every default run and must be switched on. StorageUnit hours are fixed inputs; there is no minimum-duration rule and nothing makes a store seasonal beyond the cyclic state of charge of one weather year. Candidates sit at every bus with no siting or geological cap (no CAES cavern or gravity shaft data). No degradation, cycle limits, self-discharge, state-of-charge dependent behaviour, diabatic CAES, liquid-air cold recycling or discrete gravity masses. Myopic sector runs drop Battery vintages from the plant list; the existing fleet, when attached, is fixed and not retired by age.
