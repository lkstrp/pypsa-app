---
out_of_box:
  provenance: scripts/add_electricity.py:attach_wind_and_solar; scripts/determine_availability_matrix.py:max_depth;
    scripts/determine_availability_matrix.py:min_depth; scripts/determine_availability_matrix.py:max_shore_distance;
    scripts/build_renewable_profiles.py:average_distance; scripts/add_existing_baseyear.py:add_existing_renewables
levers:
- key: electricity.renewable_carriers
  effect: Which offshore carriers exist (offwind-ac, offwind-dc, offwind-float); drop
    them for a landlocked scope (determine_availability_matrix asserts on empty offshore
    regions).
  default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, hydro]'
  provenance: config/config.default.yaml:renewable_carriers; scripts/determine_availability_matrix.py:regions
- key: electricity.extendable_carriers.Generator
  effect: Which carriers the model may build. A list replaces the default, never adds
    to it. A carrier left out keeps its fixed vintages and builds nothing.
  default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
    CCGT] (nwe-power-50 keeps it)'
  provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_wind_and_solar
- key: renewable.offwind-ac.max_depth
  effect: Deepest water [m] for fixed-bottom sites (GEBCO; same key under offwind-dc).
    Raising it overlaps the floating band unless offwind-float min_depth moves too.
  default: '60.0'
  provenance: config/config.default.yaml:max_depth; scripts/determine_availability_matrix.py:max_depth
- key: renewable.offwind-float.min_depth
  effect: Shallow edge [m] of the floating band (water shallower than this is excluded).
  default: '60.0'
  provenance: config/config.default.yaml:min_depth; scripts/determine_availability_matrix.py:min_depth
- key: renewable.offwind-float.max_depth
  effect: Deep edge [m] of the floating band.
  default: '1000.0'
  provenance: config/config.default.yaml:max_depth; scripts/determine_availability_matrix.py:max_depth
- key: renewable.offwind-ac.max_shore_distance
  effect: offwind-ac only within this distance [m] of the coast.
  default: '30000.0'
  provenance: config/config.default.yaml:max_shore_distance; scripts/determine_availability_matrix.py:max_shore_distance
- key: renewable.offwind-dc.min_shore_distance
  effect: offwind-dc only beyond this distance [m]; float has no shore band (both
    keys empty).
  default: '30000.0'
  provenance: config/config.default.yaml:min_shore_distance; scripts/determine_availability_matrix.py:min_shore_distance
- key: renewable.offwind-ac.ship_threshold
  effect: Cells with ship density above this are excluded (same key under -dc and
    -float); lower is stricter.
  default: '400'
  provenance: config/config.default.yaml:ship_threshold; scripts/determine_availability_matrix.py:ship_threshold
- key: renewable.offwind-ac.natura
  effect: Exclude marine protected areas (same key under -dc and -float).
  default: 'true'
  provenance: config/config.default.yaml:natura; scripts/determine_availability_matrix.py:natura
- key: renewable.offwind-ac.resource.turbine
  effect: atlite power curve, a name or a dict of year to turbine (per carrier; float
    defaults to NREL_ReferenceTurbine_5MW_offshore).
  default: NREL_ReferenceTurbine_2020ATB_5.5MW
  provenance: config/config.default.yaml:turbine; scripts/build_renewable_profiles.py:models
- key: renewable.offwind-ac.capacity_per_sqkm
  effect: MW per km2 of eligible sea; scales the potential (p_nom_max). Same default
    under -dc and -float.
  default: '2'
  provenance: config/config.default.yaml:capacity_per_sqkm; scripts/build_renewable_profiles.py:capacity_per_sqkm
- key: renewable.offwind-ac.correction_factor
  effect: Scalar derating of the profile (wake, availability; float motion losses
    only through it). Same default under -dc and -float.
  default: '0.8855'
  provenance: config/config.default.yaml:correction_factor; scripts/build_renewable_profiles.py:correction_factor
- key: renewable.offwind-ac.landfall_length
  effect: Land cable [km] priced at '<carrier>-connection-underground' (dc 30, float
    40).
  default: '20.0'
  provenance: config/config.default.yaml:landfall_length; scripts/add_electricity.py:landfall_lengths
- key: lines.length_factor
  effect: Scales the crow-flies distance in the connection cost (and line lengths).
  default: '1.25'
  provenance: config/config.default.yaml:length_factor; scripts/add_electricity.py:line_length_factor
- key: electricity.estimate_renewable_capacities.technology_mapping
  effect: Overnight runs only, maps powerplantmatching 'Offshore' onto one carrier.
    Myopic runs (nwe-power-50) skip it and take the fleet from IRENA statistics.
  default: '{Offshore: offwind-ac, Onshore: onwind, PV: solar}'
  provenance: config/config.default.yaml:technology_mapping; scripts/add_electricity.py:attach_renewable_powerplants
- key: solving.constraints.CCL
  effect: National minimum and maximum per carrier from the limits file; binds the
    extendable generators only.
  default: 'false'
  provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
- key: solving.agg_p_nom_limits
  effect: 'The limits file (file), whether the fixed fleet counts (include_existing),
    and agg_offwind: true merges offwind-ac/dc/float into one offwind-all row.'
  default: '{agg_offwind: false, agg_solar: false, include_existing: false, file: data/agg_p_nom_minmax.csv}'
  provenance: config/config.default.yaml:agg_p_nom_limits; scripts/solve_network.py:add_CCL_constraints
- key: adjustments.electricity
  effect: 'Multiply (factor) or set (absolute) an attribute of every component of a
    carrier, {factor: {Generator: {<carrier>: {<attribute>: value}}}, absolute: false};
    applied last in compose_network.'
  default: 'false'
  provenance: config/config.default.yaml:adjustments; scripts/compose_network.py:maybe_adjust_costs_and_potentials
- key: costs.overwrites
  effect: 'Cost-table values, {attribute: {technology: value}}: the turbine row offwind
    (ac and dc), offwind-float, the -station and -connection-* rows.'
  default: '{}'
  provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:prepare_costs
- key: costs.custom_cost_fn
  effect: CSV of cost rows by horizon, technology, parameter (the path without the
    deprecation warning).
  default: data/custom_costs.csv
  provenance: config/config.default.yaml:custom_cost_fn; scripts/process_cost_data.py:overwrite_costs
boundary:
# --- the four routes ---
- variant: national limits on (the switches of the limits route below)
  how: config
  config:
    solving.constraints.CCL: true
    solving.agg_p_nom_limits.include_existing: true
  note: Cite these keys with the next entry. Alone they activate only the shipped
    placeholder rows (DE minimums of 0.1 MW); the fleet covers them except DE offwind-dc,
    which then gets 0.1 MW.
- variant: national minimum or maximum of offshore wind in one country
  how: edit
  edit:
    file: data/agg_p_nom_minmax.csv
    place: country,carrier,,,,,,
  config:
    solving.constraints.CCL: true
    solving.agg_p_nom_limits.include_existing: true
  note: 'Values in MW per country and carrier, columns min and max per horizon (2030,
    2040, 2050); the run reads only its horizon''s pair. Replace the 2030 min (or max)
    of the row, e.g. DE,offwind-ac (shipped 0.1); add a row for a country or for offwind-float,
    which has none. Without agg_offwind each carrier is its own row. The limit binds
    the extendable generators; with include_existing the fixed fleet alive at the horizon
    (build_year + lifetime >= horizon) is subtracted from the bound, so the number is
    the national total (DE has 9.6 GW offwind-ac on nwe-power-50). Without it a minimum
    counts new build only. A maximum below the fleet stops new build; the fleet stays.
    Not under perfect foresight (the constraint asserts a horizon)'
- variant: wind and solar held at today's capacity (no new build)
  how: config
  config:
    electricity.extendable_carriers.Generator: [OCGT, CCGT]
  note: 'Tested on nwe-power-50 (2026-12-09): no new wind or solar (the reference
    built 127 GW), 4.6 GW more CCGT, system cost 40.8 to 46.3 bn EUR/a, prices up 11
    to 38 EUR/MWh (DE 70.6 to 91.2). The list replaces the default, so this freezes all wind and solar together.
    For offshore alone write [solar, solar-hsat, onwind, OCGT, CCGT]. Today in nwe-power-50
    is the fixed vintages: IRENA yearly additions per country, spread over the regions
    by potential, in 5-year groups (build years 2000 to 2025); all offshore sits on
    offwind-ac (DE 9.6 GW). The 2030 generators stay with p_nom 0. Capacity whose 30-year
    lifetime ended before the horizon was dropped when composing; in later horizons
    vintages keep retiring and nothing replaces them'
- variant: offshore wind cheaper or dearer
  how: config
  config:
    adjustments.electricity.factor.Generator.offwind-ac.capital_cost: <factor>
    adjustments.electricity.factor.Generator.offwind-dc.capital_cost: <factor>
    adjustments.electricity.factor.Generator.offwind-float.capital_cost: <factor>
    adjustments.electricity.absolute: false
  note: 'Tested on nwe-power-50 (2026-12-09, 0.8): offwind-ac capital cost 320.6 to
    256.5 kEUR/MW/a; new offshore 0 to 8.5 GW (2.4 ac, 6.1 dc), new onshore 73.8 to 61.2
    GW, single-axis solar 26.1 to 20.9 GW, system cost 40.8 to 40.6 bn EUR/a, prices
    down by under 0.5 EUR/MWh (PL 2.7). Multiplies the whole annualised capital cost of
    each generator, turbine, station and connection together, in every country (a {year:
    factor} dict per horizon); fixed vintages are scaled too, which moves only the
    reported cost. Keep the carriers meant. The alternative is costs.overwrites keyed
    {attribute: {technology: value}}, e.g. investment of offwind (turbine of ac and
    dc) or offwind-float; it rebuilds the cost table only'
- variant: less (or more) sea area per MW of offshore wind
  how: config
  config:
    renewable.offwind-ac.capacity_per_sqkm: <MW per km2>
    renewable.offwind-dc.capacity_per_sqkm: <MW per km2>
    renewable.offwind-float.capacity_per_sqkm: <MW per km2>
  note: 'Default 2 each; set only the carriers meant. Only
    the carriers'' profiles rebuild (minutes; the same change on onshore wind took 7 minutes
    on z3 with the availability matrices from the cache).
    In a myopic run the new potential minus the fixed fleet is what can be built'
# --- siting and resource ---
- variant: deeper fixed-bottom sites, or a moved AC-DC boundary
  how: config
  config:
    renewable.offwind-ac.max_depth: <m>
    renewable.offwind-dc.max_depth: <m>
    renewable.offwind-float.min_depth: <m>
    renewable.offwind-ac.max_shore_distance: <m>
    renewable.offwind-dc.min_shore_distance: <m>
  note: Set only the keys that change; keep float's min_depth equal to the fixed-bottom
    max_depth so no sea is counted twice or lost. Rebuilds the offshore profiles (hours).
- variant: narrower or wider floating band, or a shore-distance band for floating
  how: config
  config:
    renewable.offwind-float.min_depth: <m>
    renewable.offwind-float.max_depth: <m>
    renewable.offwind-float.min_shore_distance: <m>
    renewable.offwind-float.max_shore_distance: <m>
- variant: stricter shipping-lane or protected-area exclusion
  how: config
  config:
    renewable.offwind-ac.ship_threshold: <density>
    renewable.offwind-dc.ship_threshold: <density>
    renewable.offwind-float.ship_threshold: <density>
    renewable.offwind-ac.natura: true
- variant: another turbine, or turbines improving per horizon
  how: config
  config:
    renewable.offwind-ac.resource.turbine: '<atlite turbine, or {year: turbine}>'
    renewable.offwind-dc.resource.turbine: '<atlite turbine, or {year: turbine}>'
    renewable.offwind-float.resource.turbine: '<atlite turbine, or {year: turbine}>'
  note: set only the carriers meant; rebuilds their profiles. Per-year profiles are picked in myopic runs by add_brownfield (adjust_renewable_profiles)
- variant: no floating wind
  how: config
  config:
    electricity.renewable_carriers: [solar, solar-hsat, onwind, offwind-ac, offwind-dc,
      hydro]
    electricity.extendable_carriers.Generator: [solar, solar-hsat, onwind, offwind-ac,
      offwind-dc, OCGT, CCGT]
  note: 'Tested on nwe-power-50 (2026-12-23, network built, not solved): no offwind-float
    generator and no such carrier is left; the offwind-ac and offwind-dc generators
    are unchanged. Both lists are written whole, the study''s other entries kept'
# --- costs and fleet in code or data ---
- variant: station or connection cost rows, float platform cost
  how: edit
  edit:
    file: data/custom_costs.csv
  note: rows offwind-ac-station, offwind-ac-connection-submarine, -underground (dc
    and float twins) and offwind-float; float rows do not touch ac or dc, the offwind
    turbine row is shared by ac and dc
- variant: another connection cost formula (distance-independent, hub-based)
  how: edit
  edit:
    file: scripts/add_electricity.py
    place: attach_wind_and_solar
  note: the supcar == 'offwind' branch is the only costing site
- variant: existing offshore fleet split between ac, dc and float
  how: edit
  edit:
    file: scripts/add_existing_baseyear.py
    place: add_existing_renewables
  note: 'tech_map there sends all IRENA offshore to offwind-ac; IRENA does not tell
    floating from fixed-bottom, so a split needs a share or project data. Overnight
    runs read technology_mapping instead (a curated data/custom_powerplants.csv plus
    an edit of attach_renewable_powerplants)'
# --- not here ---
- variant: depth-graded floating capex, mooring or platform-motion physics
  how: out_of_reach
  nearest: offshore wind cheaper or dearer, on offwind-float
  note: one capex per carrier; a second float carrier needs its own cost rows and
    code, since attach_wind_and_solar keys the float branch on the name
- variant: an explicit offshore grid (hubs, shared cables, meshed topology)
  how: out_of_reach
  nearest: another connection cost formula
  note: connection is a cost adder, not network components
where:
- change: eligibility (depth bands, shore bands, shipping, natura)
  anchor: scripts/determine_availability_matrix.py (rule determine_availability_matrix,
    offshore regions)
  provenance: scripts/determine_availability_matrix.py:min_depth; rules/build_electricity.smk:determine_availability_matrix
- change: profile, potential and distance to shore
  anchor: scripts/build_renewable_profiles.py (rule build_renewable_profiles)
  provenance: scripts/build_renewable_profiles.py:average_distance; rules/build_electricity.smk:build_renewable_profiles
- change: generator attachment, connection cost, float cost branch
  anchor: scripts/add_electricity.py::attach_wind_and_solar (supcar 'offwind', midcar
    'float')
  provenance: scripts/add_electricity.py:connection_cost; scripts/add_electricity.py:midcar
- change: existing fleet (myopic) and the potential left for new build
  anchor: scripts/add_existing_baseyear.py::add_existing_renewables; scripts/add_brownfield.py::adjust_renewable_capacity_limits
  provenance: scripts/add_existing_baseyear.py:add_existing_renewables; scripts/add_brownfield.py:adjust_renewable_capacity_limits
- change: cost and potential adjustments
  anchor: scripts/compose_network.py (maybe_adjust_costs_and_potentials, defined
    in prepare_network.py)
  provenance: scripts/compose_network.py:maybe_adjust_costs_and_potentials; scripts/prepare_network.py:modify_attribute
- change: national limits
  anchor: scripts/solve_network.py::add_CCL_constraints
  provenance: scripts/solve_network.py:add_CCL_constraints
- change: shipping-density raster
  anchor: rule build_ship_raster
  provenance: rules/build_electricity.smk:build_ship_raster
asserts:
- name: no-new-wind-or-solar
  variant: wind and solar held at today's capacity (no new build)
  check: not n.generators.loc[n.generators.carrier.isin(['onwind', 'solar', 'solar-hsat',
    'offwind-ac', 'offwind-dc', 'offwind-float']), 'p_nom_extendable'].any()
  stage: prepared
  note: false on the reference, which has one extendable generator per bus and carrier
- name: offshore-capital-cost-scaled
  variant: offshore wind cheaper or dearer
  check: abs(n.generators.loc[(n.generators.carrier == 'offwind-ac') & n.generators.p_nom_extendable,
    'capital_cost'].mean() / 320568.3 - <factor>) < 0.001
  stage: prepared
  note: 320568.3 EUR/MW/a is the reference mean for offwind-ac (offwind-dc 364410.1,
    offwind-float 466888.6)
data_dependencies:
- input: weather cutout (default europe-2013-sarah3-era5)
  required_for: offshore wind profiles
  availability: retrieved from archive by default
- input: GEBCO bathymetry, ship density raster, natura.tiff
  required_for: depth bands, shipping and protected-area exclusion
  availability: retrieved or built by the workflow
- input: offshore_shapes.geojson, offshore_regions.geojson, country_shapes.geojson
  required_for: siting area, per-bus aggregation, shore bands
  availability: built by build_shapes, simplify_network, cluster_network
- input: cost rows offwind, offwind-float, <carrier>-station, <carrier>-connection-submarine
    and -underground
  required_for: capital cost with the connection adder
  availability: exists by default (process_cost_data)
- input: IRENA capacity statistics (powerplantmatching IRENASTAT)
  required_for: the existing offshore fleet in myopic runs
  availability: exists by default; no floating split and no project pipeline
---

## Approach

Three offshore carriers, all renewable and extendable by default. offwind-ac sits within 30 km of the coast and offwind-dc beyond it, both in water up to 60 m deep; offwind-float covers 60 to 1000 m at any distance (min_depth inverts the GEBCO exclusion, so the bands do not overlap). All three exclude shipping lanes (ship_threshold 400) and natura areas, use 2 MW/km2 and correction_factor 0.8855; ac and dc use the NREL 2020ATB 5.5 MW turbine, float the older NREL 5 MW offshore turbine.

Capital cost per region = turbine row + '<carrier>-station' + length_factor x (distance to shore x '<carrier>-connection-submarine' + landfall_length x '<carrier>-connection-underground'). The turbine row is the shared 'offwind' for ac and dc and its own 'offwind-float' for float; landfall is 20, 30 and 40 km. On nwe-power-50 the mean is 320,568 (ac), 364,410 (dc) and 466,889 (float) EUR/MW/a.

Existing fleet in a myopic run (nwe-power-50): IRENA statistics give yearly additions per country, spread over the country's regions by potential and grouped into fixed vintages; all of it lands on offwind-ac (9.6 GW in Germany). The extendable 2030 generator per region has the potential left after the fleet. Germany builds no new offshore in the reference. Overnight runs take plant-level data via technology_mapping instead.

## Mechanism

determine_availability_matrix (offshore regions; depth, shore, ship and natura exclusions) -> build_renewable_profiles (profile, p_nom_max, average distance to the onshore region) -> compose_network: attach_wind_and_solar (costs as above), add_existing_baseyear (vintages, first myopic horizon), adjust_renewable_capacity_limits (potential minus fleet), adjustments last -> solve_network (add_CCL_constraints when CCL is on; agg_offwind merges the three into offwind-all).

## Not covered

Connection is a cost adder: no offshore hubs or meshed grid, no endogenous AC or DC choice (a fixed 30 km rule). No wake model beyond the scalar correction factor. No existing floating fleet (IRENA has no foundation split), no mooring or motion physics, one floating capex for the whole 60 to 1000 m band. Floating has one set of connection rows, no AC/DC distinction.
