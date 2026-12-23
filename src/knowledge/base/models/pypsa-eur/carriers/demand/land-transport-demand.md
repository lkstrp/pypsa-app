---
out_of_box:
  provenance: scripts/build_transport_demand.py:build_transport_demand;scripts/prepare_sector_network.py:add_land_transport;scripts/prepare_sector_network.py:add_EVs;scripts/build_energy_totals.py:build_transport_data
levers:
- key: sector.enabled
  effect: Sector mode. Land transport exists only with it on; a power-only run has
    it false. Turning it on brings every other sector switch that is not set off.
  default: 'true (false in power-only runs)'
  provenance: config/config.default.yaml:enabled;rules/compose.smk:sector_enabled
- key: sector.transport
  effect: Gate for all land transport (EV, fuel cell and oil loads).
  default: 'true'
  provenance: config/config.default.yaml:transport;scripts/prepare_sector_network.py:add_land_transport
- key: sector.land_transport_electric_share
  effect: EV share of land transport per horizon, a dict of year to share; sizes the EV load,
    chargers, fleet battery and V2G. Years between keys are interpolated.
  default: '{2020: 0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85, 2050:
    1}'
  provenance: config/config.default.yaml:land_transport_electric_share;scripts/prepare_sector_network.py:land_transport_{engine}_share
- key: sector.land_transport_fuel_cell_share
  effect: Fuel-cell (hydrogen) share per horizon; an H2 load on the nodal H2 buses.
  default: 0 for every year
  provenance: config/config.default.yaml:land_transport_fuel_cell_share;scripts/prepare_sector_network.py:land_transport_{engine}_share
- key: sector.land_transport_ice_share
  effect: Combustion (oil) share per horizon. The three shares should sum to 1; another
    sum only warns and scales the demand.
  default: '{2020: 1, 2025: 0.95, 2030: 0.8, 2035: 0.55, 2040: 0.3, 2045: 0.15, 2050:
    0}'
  provenance: config/config.default.yaml:land_transport_ice_share;scripts/prepare_sector_network.py:check_land_transport_shares
- key: sector.transport_electric_efficiency
  effect: EV efficiency [100 km/MWh]; the km demand is divided by it. Higher means
    less EV electricity.
  default: '53.19'
  provenance: config/config.default.yaml:transport_electric_efficiency;scripts/prepare_sector_network.py:add_EVs
- key: sector.transport_fuel_cell_efficiency
  effect: Fuel-cell efficiency [100 km/MWh H2], about 56 % of the EV value.
  default: '30.003'
  provenance: config/config.default.yaml:transport_fuel_cell_efficiency;scripts/prepare_sector_network.py:add_fuel_cell_cars
- key: sector.transport_ice_efficiency
  effect: Combustion efficiency [100 km/MWh oil].
  default: '16.0712'
  provenance: config/config.default.yaml:transport_ice_efficiency;scripts/prepare_sector_network.py:transport_ice_efficiency
- key: sector.transport_heating_deadband_lower
  effect: Temperature below which vehicles use more energy (with transport_heating_deadband_upper
    for cooling).
  default: '15.0'
  provenance: config/config.default.yaml:transport_heating_deadband_lower;scripts/build_transport_demand.py:transport_heating_deadband_lower
- key: sector.EV_lower_degree_factor
  effect: Extra EV consumption per degree below the deadband (EV_upper_degree_factor
    above it).
  default: '0.98 (upper 0.63)'
  provenance: config/config.default.yaml:EV_lower_degree_factor;scripts/prepare_sector_network.py:get_temp_efficency
- key: sector.ICE_lower_degree_factor
  effect: Extra combustion and fuel-cell consumption per degree below the deadband
    (ICE_upper_degree_factor above it).
  default: '0.375 (upper 1.6)'
  provenance: config/config.default.yaml:ICE_lower_degree_factor;scripts/build_transport_demand.py:ICE_lower_degree_factor
- key: energy.energy_totals_year
  effect: Statistics year of the energy totals and the car stock; moves every sector's
    baseline, not only transport.
  default: '2023'
  provenance: config/config.default.yaml:energy_totals_year;scripts/build_transport_demand.py:build_nodal_transport_data
- key: sector.bev_charge_rate
  effect: Charger power per car [MW]; sizes the BEV charger and V2G links.
  default: '0.011'
  provenance: config/config.default.yaml:bev_charge_rate;scripts/prepare_sector_network.py:add_EVs
- key: sector.bev_charge_efficiency
  effect: Efficiency of charging and of V2G discharging (round trip 0.81 at 0.9).
  default: '0.9'
  provenance: config/config.default.yaml:bev_charge_efficiency;scripts/prepare_sector_network.py:add_EVs
- key: sector.bev_dsm
  effect: Managed charging. True adds the fleet battery Store so charging can shift;
    false is uncontrolled charging and also removes V2G.
  default: 'true'
  provenance: config/config.default.yaml:bev_dsm;scripts/prepare_sector_network.py:add_EVs
- key: sector.bev_dsm_availability
  effect: Share of the fleet taking part in managed charging and V2G; scales the Store
    energy and the V2G power.
  default: '0.5'
  provenance: config/config.default.yaml:bev_dsm_availability;scripts/prepare_sector_network.py:add_EVs
- key: sector.bev_energy
  effect: Battery energy per car [MWh]; scales the fleet Store.
  default: '0.05'
  provenance: config/config.default.yaml:bev_energy;scripts/prepare_sector_network.py:add_EVs
- key: sector.bev_avail_max
  effect: Plug-in availability at the weekly traffic minimum (night).
  default: '0.95'
  provenance: config/config.default.yaml:bev_avail_max;scripts/build_transport_demand.py:bev_availability_profile
- key: sector.bev_avail_mean
  effect: Mean plug-in availability; too low against bev_avail_max turns peak-traffic
    availability negative (warned, can make the run infeasible).
  default: '0.8'
  provenance: config/config.default.yaml:bev_avail_mean;scripts/build_transport_demand.py:bev_availability_profile
- key: sector.bev_dsm_restriction_value
  effect: Minimum state of charge at the daily departure hour; 0 frees the shifting
    entirely.
  default: '0.8'
  provenance: config/config.default.yaml:bev_dsm_restriction_value;scripts/build_transport_demand.py:bev_dsm_profile
- key: sector.bev_dsm_restriction_time
  effect: Hour of the day the departure state of charge binds.
  default: '7'
  provenance: config/config.default.yaml:bev_dsm_restriction_time;scripts/build_transport_demand.py:bev_dsm_profile
- key: sector.v2g
  effect: Vehicle-to-grid link from the fleet battery back to the grid; does nothing
    unless bev_dsm is true.
  default: 'true'
  provenance: config/config.default.yaml:v2g;scripts/prepare_sector_network.py:add_EVs
- key: sector.electricity_distribution_grid
  effect: True moves chargers and V2G to the low-voltage bus, behind the distribution
    grid link.
  default: 'true'
  provenance: config/config.default.yaml:electricity_distribution_grid;scripts/prepare_sector_network.py:insert_electricity_distribution_grid
boundary:
- variant: add EV demand to a power-only run (sector mode, land transport only)
  how: config
  config:
    sector.enabled: true
    sector.transport: true
    sector.heating: false
    sector.biomass: false
    sector.industry: false
    sector.shipping: false
    sector.aviation: false
    sector.agriculture: false
    sector.fossil_fuels: true
    sector.electrolysis: false
    sector.hydrogen_fuel_cell: false
    sector.hydrogen_turbine: false
    sector.hydrogen_underground_storage: false
    sector.H2_network: false
    sector.H2_retrofit: false
    sector.gas_network: false
    sector.gas_distribution_grid: false
    sector.methanation: false
    sector.SMR: false
    sector.SMR_cc: false
    sector.coal_cc: false
    sector.ccgt_cc: false
    sector.allam_cycle_gas: false
    sector.dac: false
    sector.co2_network: false
    sector.co2_spatial: false
    sector.co2_vent: false
    sector.regional_co2_sequestration_potential.enable: false
    sector.ammonia: false
    sector.electricity_distribution_grid: false
    sector.electricity_grid_connection: false
    sector.transmission_efficiency.enable: []
    sector.solar_thermal: false
    sector.biomass_spatial: false
    sector.cluster_heat_buses: false
    sector.imports.enable: false
    industry.temporal_electricity_industry_load: false
  note: 'Tested on nwe-power-50 (2026-12-08). The block is the whole route: take
    every key, since a switch left out brings hydrogen, gas or CO2 parts back. The
    model has no EV demand outside sector mode; do not build one with an edit. The
    EV share is the default for the run''s year (0.2 in 2030) unless the next entry
    is added. Managed charging and
    V2G are on by default; the next groups turn them off. Say before the change what
    else moves: the other 80 % of road transport enters as oil demand with its CO2
    (system cost 41 to 164 bn EUR/a on nwe-power-50), fossil plants are rebuilt as
    links, the existing biomass and waste plants are gone (biomass true with biomass_spatial
    false fails in compose_network). Compare the result only with runs also in sector
    mode. Show resources/<run>/transport_demand.csv once it is built.'
- variant: EV share for the run's year
  how: config
  config:
    sector.land_transport_electric_share.<year>: <share>
    sector.land_transport_ice_share.<year>: <1 - share>
    sector.land_transport_fuel_cell_share.<year>: 0
  note: One key per year of the run; set all three so they sum to 1. Out of the box
    the share rises from 0.2 in 2030 to 1 in 2050.
- variant: hydrogen (fuel cell) vehicle share for the run's year
  how: config
  config:
    sector.land_transport_fuel_cell_share.<year>: <h2 share>
    sector.land_transport_electric_share.<year>: <share>
    sector.land_transport_ice_share.<year>: <1 - share - h2 share>
  note: The load sits on the nodal H2 buses and needs a hydrogen supply (electrolysis),
    which the power-only route above turns off. For trucks only, fold the truck fraction
    of road energy into the share offline.
- variant: scale total land-transport demand
  how: config
  config:
    sector.land_transport_electric_share.<year>: <share x factor>
    sector.land_transport_ice_share.<year>: <(1 - share) x factor>
  note: Shares that do not sum to 1 only warn and scale the demand (check_land_transport_shares).
    There is no demand-factor key, and adjustments.sector cannot scale the loads (time-series
    p_set).
- variant: uncontrolled charging (no managed charging, no V2G)
  how: config
  config:
    sector.bev_dsm: false
  note: Charging follows driving within plug-in availability; the fleet battery and
    V2G are gone.
- variant: size of the flexible fleet and the departure rule
  how: config
  config:
    sector.bev_dsm_availability: <fleet share>
    sector.bev_energy: <MWh per car>
    sector.bev_charge_rate: <MW per car>
    sector.bev_dsm_restriction_value: <state of charge>
    sector.bev_dsm_restriction_time: <hour>
  note: Set only the keys that change; bev_avail_max and bev_avail_mean set the plug-in
    profile.
- variant: different weekly plug-in availability shape (workplace charging, say)
  how: edit
  edit:
    file: scripts/build_transport_demand.py
    place: bev_availability_profile
  note: The shape is derived from passenger-car traffic counts there.
- variant: priced or extendable chargers, or vehicle costs in the objective
  how: edit
  edit:
    file: scripts/prepare_sector_network.py
    place: add_EVs
  note: The BEV charger has a fixed, free p_nom (lifetime 1); add p_nom_extendable
    and a capital_cost there, or a per-car annuity scaled by number_cars. No cost
    row exists (sourcing one is data).
- variant: vehicle-to-grid off, managed charging kept
  how: config
  config:
    sector.v2g: false
- variant: V2G with its own participation, efficiency, owner compensation or bidirectional-charger
    cost
  how: edit
  edit:
    file: scripts/prepare_sector_network.py
    place: add_EVs
  note: The V2G link reuses bev_dsm_availability and bev_charge_efficiency and costs
    nothing; a new key must be threaded through the options.
- variant: battery degradation cost or annual V2G energy caps
  how: out_of_reach
  nearest: 'vehicle-to-grid off, managed charging kept; or a smaller flexible fleet'
  note: Needs custom constraints in scripts/solve_network.py (extra_functionality).
- variant: drivetrain efficiencies and temperature sensitivity
  how: config
  config:
    sector.transport_electric_efficiency: <100 km/MWh>
    sector.transport_fuel_cell_efficiency: <100 km/MWh>
    sector.transport_ice_efficiency: <100 km/MWh>
    sector.EV_lower_degree_factor: <share per degree>
    sector.ICE_lower_degree_factor: <share per degree>
    sector.transport_heating_deadband_lower: <degrees C>
  note: Set only the keys that change.
- variant: own transport demand series or car stock
  how: edit
  edit:
    file: scripts/build_transport_demand.py
    place: build_nodal_transport_data
  note: Read the own series or the 'number cars' and 'average fuel efficiency' from
    a file under data/ there, in place of transport_data.csv.
- variant: country-specific weekly traffic and plug-in profiles (or a truck profile)
  how: edit
  edit:
    file: scripts/build_transport_demand.py
    place: build_transport_demand
  note: The kfz.csv (all vehicles) and pkw.csv (cars) weekly counts are German BASt
    data applied to every country; read same-format counts from data/ instead. A
    truck profile needs a third extraction from the BASt files (scripts/build_mobility_profiles.py).
- variant: electrify trucks or buses together with all road transport
  how: config
  config:
    sector.land_transport_electric_share.<year>: <share>
    sector.land_transport_ice_share.<year>: <1 - share>
  note: The model has one road aggregate, so trucks and buses cannot be targeted alone.
    A truck-only uptake can be approximated offline as the truck fraction of road
    energy ('total heavy duty road freight' in energy_totals.csv) times the truck
    uptake. Charger, battery and profile stay car-like; for catenary trucks this also
    grants a battery they do not have.
- variant: a separate truck or bus segment with its own share
  how: edit
  edit:
    file: scripts/build_transport_demand.py
    place: build_transport_demand
  note: The energy columns exist unused ('total heavy duty road freight', 'total other
    road passenger'); carve them out of the aggregate there and add a second load
    block with its own share in add_land_transport.
- variant: catenary trucks as a direct grid load
  how: edit
  edit:
    file: scripts/prepare_sector_network.py
    place: add_land_transport
  note: A plain load on the AC buses following the driving profile, without store
    or charger, carved from the truck fraction; a new key must be threaded through
    the options.
- variant: hydrogen refuelling overhead or flexible refuelling
  how: edit
  edit:
    file: scripts/prepare_sector_network.py
    place: add_fuel_cell_cars
  note: The H2 load follows driving rigidly; a station Store or a compression Link
    between the H2 bus and the load goes there. Derating transport_fuel_cell_efficiency
    is the config-only approximation.
- variant: truck, bus or catenary segment with its own config keys, rule outputs or
    infrastructure
  how: out_of_reach
  nearest: electrify trucks or buses together with all road transport
  note: New outputs of build_energy_totals and build_transport_demand, new sector
    keys, and for catenary a corridor topology with cost rows.
- variant: endogenous drivetrain choice, megawatt charging, electric road systems,
    charging tariffs or transit networks
  how: out_of_reach
  nearest: a scenario set over the share keys (method transport-shares)
  note: Shares are exogenous; no vehicle, charger or corridor costs and no freight-corridor
    data exist.
where:
- change: sector mode (whether any land transport is built)
  anchor: rules/compose.smk (sector_enabled) and the Snakefile
  provenance: rules/compose.smk:sector_enabled;Snakefile:enabled
- change: km demand, weekly shape and ICE temperature correction
  anchor: rule build_transport_demand -> scripts/build_transport_demand.py:build_transport_demand
  provenance: rules/build_sector.smk:build_transport_demand;scripts/build_transport_demand.py:build_transport_demand
- change: plug-in availability and departure state of charge
  anchor: scripts/build_transport_demand.py:bev_availability_profile, bev_dsm_profile
  provenance: scripts/build_transport_demand.py:bev_availability_profile;scripts/build_transport_demand.py:bev_dsm_profile
- change: share reading and the drivetrain loads
  anchor: scripts/prepare_sector_network.py:add_land_transport (add_EVs, add_fuel_cell_cars,
    add_ice_cars)
  provenance: scripts/prepare_sector_network.py:add_land_transport;scripts/prepare_sector_network.py:check_land_transport_shares;scripts/prepare_sector_network.py:add_fuel_cell_cars;scripts/prepare_sector_network.py:add_ice_cars
- change: EV load, BEV charger, EV battery Store and V2G link
  anchor: scripts/prepare_sector_network.py:add_EVs (rule compose_network)
  provenance: scripts/prepare_sector_network.py:add_EVs;scripts/prepare_sector_network.py:get_temp_efficency
- change: car stock and average fuel efficiency; the unused truck and bus columns
  anchor: scripts/build_energy_totals.py:build_transport_data (rule build_energy_totals)
  provenance: scripts/build_energy_totals.py:build_transport_data;rules/build_sector.smk:build_energy_totals;scripts/build_energy_totals.py:total
    heavy duty road freight;scripts/build_energy_totals.py:total other road passenger
- change: weekly traffic profiles (kfz, pkw)
  anchor: rule build_mobility_profiles -> scripts/build_mobility_profiles.py
  provenance: rules/build_sector.smk:build_mobility_profiles;scripts/build_mobility_profiles.py:BASt;config/config.default.yaml:mobility_profiles
- change: chargers and V2G moved to the low-voltage bus
  anchor: scripts/prepare_sector_network.py:insert_electricity_distribution_grid
  provenance: scripts/prepare_sector_network.py:insert_electricity_distribution_grid
- change: custom constraints on V2G or the fleet battery
  anchor: scripts/solve_network.py:extra_functionality
  provenance: scripts/solve_network.py:extra_functionality
asserts:
- name: ev-load-present
  variant: add EV demand to a power-only run (sector mode, land transport only)
  check: (n.loads.carrier == 'land transport EV').any()
  stage: prepared
  note: false on a power-only reference, which has no transport loads
- name: bev-chargers-present
  variant: EV share for the run's year
  check: (n.links.carrier == 'BEV charger').any()
  stage: prepared
- name: no-fleet-battery-when-uncontrolled
  variant: uncontrolled charging (no managed charging, no V2G)
  check: not (n.stores.carrier == 'EV battery').any() and not (n.links.carrier ==
    'V2G').any()
  stage: prepared
- name: no-v2g-when-off
  variant: vehicle-to-grid off, managed charging kept
  check: (n.stores.carrier == 'EV battery').any() and not (n.links.carrier == 'V2G').any()
  stage: prepared
data_dependencies:
- input: energy_totals.csv (JRC-IDEES, Eurostat) and transport_data.csv (cars, fuel
    efficiency)
  required_for: demand level, km conversion, charger and battery sizing
  availability: must be built (rule build_energy_totals; Europe only)
- input: BASt weekly counts kfz.csv and pkw.csv; temp_air_total.nc
  required_for: weekly demand shape, plug-in availability, temperature correction
  availability: built by the workflow; German counts applied Europe-wide
- input: nodal H2 supply
  required_for: a fuel-cell share
  availability: in default sector runs, not in the power-only route
- input: truck, bus or depot profiles; charger, V2G and catenary cost rows; corridor
    traffic
  required_for: segments, priced chargers, electric road systems
  availability: absent
demand_dimensions:
  driver: Country final energy of road and non-electric rail (JRC-IDEES/Eurostat),
    converted to km driven via the fleet average fuel efficiency
  spatial: Population-weighted energy totals and population-downscaled car counts
    per clustered region
  temporal: BASt weekly traffic profile per node time zone; temperature deadband and
    degree-factor corrections on each drivetrain's efficiency
  scenario: Per-horizon share and efficiency dicts (2020-2050) read with get(); baseline
    year via energy.energy_totals_year
---

## Approach

Demand and shares: one nodal hourly land-transport demand in driven km (100 km), split by per-horizon shares into a 'land transport EV' load, a 'land transport fuel cell' load on the H2 buses and a 'land transport oil' load, each converted with its own temperature-corrected efficiency. Out of the box (in sector mode) the EV share rises from 0.05 in 2025 and 0.2 in 2030 to 1 in 2050, the fuel-cell share is 0 in every year and the rest is oil. A power-only run has no land transport; the first ladder entry adds it.

Charging: per node an 'EV battery' bus carries the EV load and a 'BEV charger' link from the grid with fixed, free p_nom = cars x 11 kW x EV share and a plug-in availability profile (0.95 at night, 0.8 on average). With managed charging (sector.bev_dsm, on by default) a fleet battery Store of cars x 50 kWh x 0.5 participation x share lets charging shift, with 80 % state of charge required at 7 h every day. Without it charging follows driving.

Vehicle-to-grid: on by default (sector.v2g) and nested in the managed-charging block: a 'V2G' link from the fleet battery back to the grid, p_nom = cars x 11 kW x share x 0.5, efficiency 0.9 each way, free. With the distribution grid on, chargers and V2G sit on the low-voltage bus.

Heavy vehicles: trucks, buses, coaches and non-electric rail are inside the same aggregate and electrify with the same share and car-like parameters. Catenary trucks have no representation; the share is the only road-electricity handle.

Hydrogen vehicles: a rigid H2 load converted at 30.003 [100 km/MWh] with the combustion degree factors, supplied by whatever the hydrogen system builds.

## Mechanism

rule build_energy_totals writes transport_data.csv (cars, average fuel efficiency); rule build_transport_demand turns population-weighted 'total road' + 'total rail' - 'electricity rail' into the km series shaped by kfz.csv, plus avail_profile.csv and dsm_profile.csv. In rule compose_network, add_land_transport reads the shares with get() (linear between keys) and calls add_EVs (load, charger, Store if bev_dsm, V2G if bev_dsm and v2g), add_fuel_cell_cars and add_ice_cars; oil demand carries its CO2 on the supply link.

## Not covered

EV uptake is exogenous; no vehicle capital costs enter the objective and one homogeneous fleet carries trucks, buses and rail energy. There is no truck-specific representation and no endogenous competition between battery and fuel cell drivetrains: the split is hand-set. Chargers and V2G are free and not extendable; no home, work or public charging, tariffs or user behaviour; no battery degradation or V2G compensation. The weekly demand and availability shapes are German measurements applied to every country, and the departure rule is one state of charge at one hour every day. The car stock is frozen at the statistics year. No refuelling stations or H2 distribution to pumps, no flexibility on the H2 load. No catenary or electric road system, megawatt charging, depot siting or freight tonne-km. No config multiplier for total transport activity other than the share sum.
