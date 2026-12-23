---
out_of_box:
  provenance: scripts/build_electricity_demand.py:repeat_years; scripts/build_electricity_demand_base.py:upsample_load;
    scripts/build_electricity_demand_base.py:nuts3_distribution_keys; scripts/add_electricity.py:attach_load
levers:
- key: load.scaling_factor
  effect: One factor on every country's load in every hour (a float; no per-country
    form, and adjustments cannot scale a load).
  default: '1.0'
  provenance: config/config.default.yaml:scaling_factor; scripts/add_electricity.py:attach_load
- key: load.fixed_year
  effect: Take the load of this year whatever the weather year (reindexed onto the
    snapshots); false follows the snapshot year. A leap year's 29 February is dropped.
  default: 'false'
  provenance: config/config.default.yaml:fixed_year; scripts/build_electricity_demand.py:repeat_years
- key: load.distribution_key
  effect: 'Weights of NUTS3 GDP and population for spreading a country''s load over
    its regions where the EU27 energy-atlas raster does not apply (GB has its own
    statistics); both keys are read.'
  default: '{gdp: 0.6, population: 0.4}'
  provenance: config/config.default.yaml:distribution_key; scripts/build_electricity_demand_base.py:nuts3_distribution_keys
- key: load.substation_only
  effect: Attach load only to substation buses.
  default: 'true'
  provenance: config/config.default.yaml:substation_only; scripts/build_electricity_demand_base.py:upsample_load
- key: load.fill_gaps.enable
  effect: Fill gaps in the measured series (interpolation, week-shifted copies).
  default: 'true'
  provenance: config/config.default.yaml:fill_gaps; scripts/build_electricity_demand.py:fill_large_gaps
- key: load.supplement_synthetic
  effect: Fill remaining holes from a synthetic demand series.
  default: 'true'
  provenance: config/config.default.yaml:supplement_synthetic; scripts/build_electricity_demand.py:repeat_years
- key: load.manual_adjustments
  effect: Hard-coded per-country fixes of the measured series.
  default: 'true'
  provenance: config/config.default.yaml:manual_adjustments; scripts/build_electricity_demand.py:manual_adjustment
- key: run.scenarios.enable
  effect: Named scenarios from a scenario file, each overriding config keys (e.g. load.scaling_factor
    high and low).
  default: 'false'
  provenance: config/config.default.yaml:scenarios
boundary:
# --- how much ---
- variant: demand higher or lower everywhere
  how: config
  config:
    load.scaling_factor: <factor>
  note: 'Tested on nwe-power-50 (2026-12-09, 1.15): total load 1,844 to 2,120 TWh;
    the solve builds 49 GW more onshore wind, 72 GW more solar, 7 GW more CCGT and 92
    GWh of batteries, prices rise 5 to 17 EUR/MWh (DE 70.6 to 80.8, FR 44.7 to 61.7),
    system cost 40.8 to 60.9 bn EUR/a, no load shed. e.g. 1.15 for 15 % more demand
    in every country and hour; the shape stays'
- variant: one country's demand higher or lower
  how: edit
  edit:
  - file: scripts/add_electricity.py
    place: load *= scaling
  note: 'Tested on nwe-power-50 (2026-12-08, Germany +20 %: German load rose 20 % within
    0.1 %, every other country unchanged). No config form exists. In attach_load, right
    after load *= scaling, add load.loc[:, load.columns.str.startswith("<CC>")] *= <factor>
    (columns are bus names starting with the two-letter country code). Several countries
    are several such lines. Check with the assert below'
- variant: several named demand levels compared (high and low)
  how: config
  config:
    run.scenarios.enable: true
  note: a scenario file with load.scaling_factor per scenario name; each scenario is
    a full run
# --- one consumer ---
- variant: a large constant consumer at one place (data centre, electrolyser plant,
    factory)
  how: edit
  edit:
  - file: scripts/add_electricity.py
    place: load *= scaling
  note: 'Tested on nwe-power-50 (2026-12-09, 1 GW near Frankfurt, 8.68 E 50.11 N):
    load up by exactly 8,760 GWh, all on the German bus nearest the place; system cost
    40.8 to 41.4 bn EUR/a. The reference load is 1,843,853 GWh (the assert''s reference
    MWh is 1843852756). In attach_load, right after load *= scaling, add dist = (n.buses.x - <lon>)
    ** 2 + (n.buses.y - <lat>) ** 2 and load[dist.loc[load.columns].idxmin()] += <MW>:
    the MW go to the bus nearest the place in every hour (a flat profile). A profile
    of its own is a series in place of the number. The model has no consumer category
    for it'
# --- when and which year ---
- variant: demand of another year, the weather staying
  how: config
  config:
    load.fixed_year: <year>
  note: 'Tested on nwe-power-50 (2026-12-09, 2019): the same 50 load buses, total load
    1,844 to 1,835 TWh (nwe-power-50 runs 2013). Measured load 2010 to 2025; the year''s
    shape and level both change. With a weather-year change (method weather-year) set
    it to keep demand apart from weather'
- variant: a country's own demand series (a projection)
  how: edit
  note: replace resources/electricity_demand.csv (UTC index, two-letter country columns)
    between build_electricity_demand and build_electricity_demand_base; no config hook
# --- where ---
- variant: how a country's demand is spread over its regions
  how: config
  config:
    load.distribution_key: {gdp: <weight>, population: <weight>}
  note: acts where the energy-atlas raster does not (outside the EU27 and GB, i.e.
    CH in nwe-power-50); EU27 countries follow the raster
# --- by sector ---
- variant: households or services demand on its own (residential, commercial)
  how: out_of_reach
  nearest: demand higher or lower everywhere, or one country's demand
  note: the measured load is one total per country with no sector split; sector runs
    add heat, transport and industry loads on top, never a household or services carve-out
- variant: demand growth by sector and year (scenario pathways)
  how: out_of_reach
  nearest: demand higher or lower everywhere, per run
  note: no per-sector growth hook in a power-only run; the sector run's pathway keys
    are on demand-scenarios-and-growth
# --- not here ---
- variant: price-responsive or elastic demand
  how: out_of_reach
  nearest: load shedding (method load-shedding) as a price cap on unserved demand
- variant: appliance or end-use detail
  how: out_of_reach
  nearest: demand higher or lower everywhere
where:
- change: measured series, gap filling, demand year
  anchor: scripts/build_electricity_demand.py (rule build_electricity_demand)
  provenance: scripts/build_electricity_demand.py:repeat_years
- change: country to region spreading
  anchor: scripts/build_electricity_demand_base.py::upsample_load / nuts3_distribution_keys
  provenance: scripts/build_electricity_demand_base.py:upsample_load; scripts/build_electricity_demand_base.py:nuts3_distribution_keys
- change: load attachment and scaling (the place to add a consumer or scale a country)
  anchor: scripts/add_electricity.py::attach_load
  provenance: scripts/add_electricity.py:def attach_load
asserts:
- name: country-load-scaled
  variant: one country's demand higher or lower
  check: n.loads_t.p_set.loc[:, n.loads.bus.map(n.buses.country) == '<CC>'].mul(n.snapshot_weightings.generators,
    axis=0).sum().sum() > <threshold MWh>
  stage: prepared
  note: put the country code and a threshold between the reference's yearly load
    of that country and the scaled one, both in MWh
- name: consumer-added
  variant: a large constant consumer at one place (data centre, electrolyser plant,
    factory)
  check: n.loads_t.p_set.mul(n.snapshot_weightings.generators, axis=0).sum().sum() >
    <reference MWh> + 0.99 * <MW> * 8760
  stage: prepared
  note: the system's yearly load rises by the consumer's MW times the hours
data_dependencies:
- input: OPSD / ENTSO-E / NESO hourly country load
  required_for: the measured series
  availability: retrieved by the workflow
- input: synthetic electricity demand
  required_for: gap filling
  availability: retrieved by the workflow
- input: energy-atlas raster, GB consumption statistics, NUTS3 GDP and population
  required_for: spreading over regions
  availability: retrieved by the workflow
demand_dimensions:
  driver: Measured national consumption (ENTSO-E/OPSD/NESO) with synthetic fill; level
    set by load.scaling_factor
  spatial: Energy-atlas raster (EU27), GB local statistics, NUTS3 GDP and population
    elsewhere
  temporal: Measured hourly profiles of the chosen year; load.fixed_year separates demand
    from weather
  scenario: None in a power-only run beyond scaling_factor and named scenarios
---

## Approach

Electricity demand is measured hourly national load (ENTSO-E, OPSD, NESO for GB, 2010 to 2025), gap-filled and spread over the regions: by the EU27 energy-atlas raster, by local statistics in GB, by NUTS3 GDP and population elsewhere. attach_load (inside compose_network) multiplies it by load.scaling_factor and adds one Load per bus, carrier electricity. In nwe-power-50 the load is the 2013 weather year's, unscaled.

It is one total per country: households, services and industry are not apart in a power-only run, and there is no future projection beyond the scaling factor. One country's growth or a new consumer at one place is a two-line edit in attach_load (entries above), run from a registered run.

## Mechanism

build_electricity_demand (sources, gaps, demand year) -> build_electricity_demand_base (spreading) -> cluster_electricity_demand (to the clustered buses) -> compose_network: add_electricity.attach_load (scaling, Loads).

## Not covered

No per-country config scaling, no sector split of the electricity load, no consumer categories (data centres, desalination), no price-responsive demand, no projection of future demand. Sector runs add heat, transport and industry electricity on top of this base, never in place of it.
