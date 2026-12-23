---
out_of_box:
  provenance: scripts/add_electricity.py:attach_wind_and_solar; scripts/determine_availability_matrix.py:distance_grid_codes;
    scripts/build_renewable_profiles.py:correction_factor; scripts/add_brownfield.py:adjust_renewable_profiles;
    scripts/add_existing_baseyear.py:add_existing_renewables
levers:
- key: electricity.renewable_carriers
  effect: Whether onwind exists. A list replaces the default.
  default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, hydro]'
  provenance: config/config.default.yaml:renewable_carriers; rules/build_electricity.smk:input_profile_tech
- key: electricity.extendable_carriers.Generator
  effect: Which carriers the model may build. A list replaces the default, never adds
    to it. A carrier left out keeps its fixed vintages and builds nothing.
  default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
    CCGT] (nwe-power-50 keeps it)'
  provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_wind_and_solar
- key: renewable.onwind.resource.turbine
  effect: atlite power curve; a name or a dict of year to turbine.
  default: Vestas_V112_3MW
  provenance: config/config.default.yaml:turbine; scripts/build_renewable_profiles.py:models
- key: renewable.onwind.capacity_per_sqkm
  effect: MW per km2 of eligible land; scales the potential (p_nom_max).
  default: '3'
  provenance: config/config.default.yaml:capacity_per_sqkm; scripts/build_renewable_profiles.py:capacity_per_sqkm
- key: renewable.onwind.corine.grid_codes
  effect: CORINE classes eligible for wind.
  default: '[12..29, 31, 32]'
  provenance: config/config.default.yaml:grid_codes; scripts/determine_availability_matrix.py:grid_codes
- key: renewable.onwind.corine.distance
  effect: Setback [m] around the classes in corine.distance_grid_codes (artificial
    surfaces 1 to 6), the urban setback.
  default: '1000.0'
  provenance: config/config.default.yaml:distance_grid_codes; scripts/determine_availability_matrix.py:distance_grid_codes
- key: renewable.onwind.natura
  effect: true excludes protected areas.
  default: 'true'
  provenance: config/config.default.yaml:natura; scripts/determine_availability_matrix.py:natura
- key: renewable.onwind.luisa
  effect: LUISA 50 m land-cover codes, or false.
  default: 'false'
  provenance: config/config.default.yaml:luisa; scripts/determine_availability_matrix.py:luisa
- key: renewable.onwind.correction_factor
  effect: Scalar on the capacity-factor series (wake, availability).
  default: '1.0'
  provenance: config/config.default.yaml:correction_factor; scripts/build_renewable_profiles.py:correction_factor
- key: renewable.onwind.resource.smooth
  effect: atlite power-curve smoothing (fleet dispersion).
  default: 'false'
  provenance: config/config.default.yaml:smooth; scripts/build_renewable_profiles.py:resource
- key: renewable.onwind.resource_classes
  effect: Capacity-factor bins per region, one generator each.
  default: '1'
  provenance: config/config.default.yaml:resource_classes; scripts/build_renewable_profiles.py:resource_classes
- key: renewable.onwind.clip_p_max_pu
  effect: Capacity factors below this are set to 0.
  default: '0.01'
  provenance: config/config.default.yaml:clip_p_max_pu; scripts/build_renewable_profiles.py:clip_p_max_pu
- key: renewable.onwind.cutout
  effect: Weather cutout; 'default' is atlite.default_cutout.
  default: default
  provenance: config/config.default.yaml:default_cutout; rules/common.smk:input_cutout
- key: electricity.estimate_renewable_capacities
  effect: Overnight runs only, the existing fleet from powerplantmatching (Onshore
    -> onwind) or IRENA totals, forced in as p_nom and p_nom_min. Myopic runs (nwe-power-50)
    skip it and add IRENA vintages in add_existing_baseyear.
  default: '{enable: true, from_powerplantmatching: true, year: 2024}'
  provenance: config/config.default.yaml:technology_mapping; scripts/add_electricity.py:attach_renewable_powerplants
- key: solving.constraints.CCL
  effect: National minimum and maximum per carrier from the limits file; binds the
    extendable generators only.
  default: 'false'
  provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
- key: solving.agg_p_nom_limits
  effect: The limits file (file, data/agg_p_nom_minmax.csv) and whether the fixed
    fleet counts toward the limits (include_existing).
  default: '{agg_offwind: false, agg_solar: false, include_existing: false, file: data/agg_p_nom_minmax.csv}'
  provenance: config/config.default.yaml:agg_p_nom_limits; scripts/solve_network.py:add_CCL_constraints
- key: adjustments.electricity
  effect: 'Multiply (factor) or set (absolute) an attribute of every component of a
    carrier, {factor: {Generator: {onwind: {<attribute>: value}}}, absolute: false};
    applied last in compose_network.'
  default: 'false'
  provenance: config/config.default.yaml:adjustments; scripts/compose_network.py:maybe_adjust_costs_and_potentials
- key: costs.overwrites
  effect: 'Cost-table values, {attribute: {technology: value}}, e.g. {investment:
    {onwind: <EUR/MW>}} (deprecated, still applied).'
  default: '{}'
  provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:prepare_costs
boundary:
# --- the four routes ---
- variant: national limits on (the switches of the limits route below)
  how: config
  config:
    solving.constraints.CCL: true
    solving.agg_p_nom_limits.include_existing: true
  note: Cite these keys with the next entry. Alone they activate only the shipped
    placeholder rows (DE minimums of 0.1 MW), which the fixed fleet already exceeds.
- variant: national minimum or maximum of onshore wind in one country
  how: edit
  edit:
    file: data/agg_p_nom_minmax.csv
    place: country,carrier,,,,,,
  config:
    solving.constraints.CCL: true
    solving.agg_p_nom_limits.include_existing: true
  note: 'Tested on nwe-power-50 (2026-12-09, DE at least 115 GW): the solve ends at
    115.0 GW (62.0 existing, 53.0 new), system cost 40.8 to 42.6 bn EUR/a; the composed
    network does not show it, the bound is a solve constraint. Values in MW per country and carrier, columns min and max per horizon (2030,
    2040, 2050); the run reads only its horizon''s pair. Replace the 2030 min (or max)
    of the row: at least 115 GW in Germany is DE,onwind,115000,,0.1,,0.1, (shipped
    0.1); add a row for a country without one (AT, CH, PL). The limit binds the extendable
    generators; with include_existing the fixed fleet alive at the horizon (build_year
    + lifetime >= horizon) is subtracted from the bound, so the number is the national
    total: the 62.0 GW German fleet counts and 53 GW must be new. Without it the 62 GW
    would not count toward a minimum. A maximum below the fleet stops new build; the
    fleet stays. Not under perfect foresight (the constraint asserts a horizon)'
- variant: wind and solar held at today's capacity (no new build)
  how: config
  config:
    electricity.extendable_carriers.Generator: [OCGT, CCGT]
  note: 'Tested on nwe-power-50 (2026-12-09): no new wind or solar (the reference
    built 127 GW), 4.6 GW more CCGT, system cost 40.8 to 46.3 bn EUR/a, prices up 11
    to 38 EUR/MWh (DE 70.6 to 91.2). The list replaces the default, so this freezes all wind and solar together.
    For onshore alone write [solar, solar-hsat, offwind-ac, offwind-dc, offwind-float,
    OCGT, CCGT]. Today in nwe-power-50 is the fixed vintages: IRENA yearly additions
    per country, spread over the regions by potential (not at plant sites), in 5-year
    groups (build years 2000 to 2025); DE 62.0 GW. The 2030 generators stay with p_nom
    0. Capacity whose 30-year lifetime ended before the horizon was dropped when composing;
    in later horizons vintages keep retiring and nothing replaces them'
- variant: onshore wind cheaper or dearer
  how: config
  config:
    adjustments.electricity.factor.Generator.onwind.capital_cost: <factor>
    adjustments.electricity.absolute: false
  note: 'Tested on nwe-power-50 (2026-12-23, 0.85, network built, not solved): the
    yearly cost of the 50 new onshore generators falls from 128,306 to 109,060 EUR/MW,
    and no other carrier moves. e.g. 0.8 for 20 % cheaper. Multiplies the annualised
    capital cost of every onwind generator in every country; fixed vintages are scaled
    too (245 here), which moves only the reported cost. A factor per horizon is a mapping
    {2030: 0.85} with the year as a number (built the same day, same result). The alternative is costs.overwrites
    keyed {attribute: {technology: value}}, e.g. investment of onwind; it rebuilds
    the cost table only'
- variant: less (or more) land per MW of onshore wind
  how: config
  config:
    renewable.onwind.capacity_per_sqkm: <MW per km2>
  note: 'Tested on nwe-power-50 (2026-12-09, 1.5): extendable onshore potential 2,684
    to 1,274 GW (DE 426 to 182 GW); only the onwind profile rebuilt (72 s), the availability
    matrices came from the cache, 7 minutes in all on z3. Default 3. In a myopic run
    the new potential minus the fixed fleet is what can be built. A siting change (below)
    reruns the availability matrix: hours'
# --- siting and resource ---
- variant: stricter siting (larger setbacks, fewer land classes)
  how: config
  config:
    renewable.onwind.corine.distance: <m>
    renewable.onwind.corine.grid_codes: <list of CORINE codes>
    renewable.onwind.natura: true
  note: set only the keys that change; rebuilds the onwind profiles (hours)
- variant: another turbine, or turbines improving per horizon
  how: config
  config:
    renewable.onwind.resource.turbine: '<atlite turbine, or {year: turbine}>'
  note: per-year profiles are picked in myopic runs by add_brownfield (adjust_renewable_profiles);
    overnight runs use the earliest year
- variant: wake or availability derating
  how: config
  config:
    renewable.onwind.correction_factor: <factor>
  note: one scalar, no spatial wake model
- variant: capacity-factor classes within a region
  how: config
  config:
    renewable.onwind.resource_classes: <bins>
- variant: another weather year
  how: config
  config:
    atlite.default_cutout: <cutout>
    snapshots.start: <year>-01-01 00:00
    snapshots.end: <year>-12-31 23:00
  note: the full route is the weather-year method
# --- fleet, turbines and siting in code or data ---
- variant: correct the existing onshore fleet of a myopic run
  how: edit
  edit:
    file: scripts/add_existing_baseyear.py
    place: add_existing_renewables
  note: the fleet is IRENA country totals spread by potential; custom_powerplants rows
    of fuel type Wind are dropped there. Overnight runs read plants instead (data/custom_powerplants.csv)
- variant: a power curve not shipped with atlite
  how: edit
  note: 'put a turbine file in atlite''s format under data/ and give its path as resource.turbine;
    the block goes straight to atlite''s wind method. A mapping there is read as year
    to turbine, so the curve cannot be written inline. Not run on this pin'
- variant: two competing turbine classes (low-wind turbines) as separate carriers
  how: out_of_reach
  nearest: another turbine, or turbines improving per horizon
  note: a new renewable.<name> block, the name added to the onshore tuple (onwind, solar,
    solar-hsat) in rules/build_electricity.smk, a cost row; wind has no joint land
    constraint, so the two would double-count land
- variant: setbacks from single objects (roads, buildings, radar), repowering at old
    sites
  how: out_of_reach
  nearest: stricter siting
  note: only raster-class buffers; vintages retire on lifetime without a link to new
    build at the same site
where:
- change: eligibility and setbacks
  anchor: scripts/determine_availability_matrix.py (rule determine_availability_matrix)
  provenance: scripts/determine_availability_matrix.py:distance_grid_codes; rules/build_electricity.smk:determine_availability_matrix
- change: profile, turbine per year, resource classes
  anchor: scripts/build_renewable_profiles.py (rule build_renewable_profiles)
  provenance: scripts/build_renewable_profiles.py:models; rules/build_electricity.smk:build_renewable_profiles
- change: generator attachment
  anchor: scripts/add_electricity.py::attach_wind_and_solar
  provenance: scripts/add_electricity.py:attach_wind_and_solar
- change: existing fleet (myopic) and the potential left for new build
  anchor: scripts/add_existing_baseyear.py::add_existing_renewables; scripts/add_brownfield.py::adjust_renewable_capacity_limits
  provenance: scripts/add_existing_baseyear.py:add_existing_renewables; scripts/add_brownfield.py:adjust_renewable_capacity_limits
- change: cost and potential adjustments
  anchor: scripts/compose_network.py (maybe_adjust_costs_and_potentials)
  provenance: scripts/compose_network.py:maybe_adjust_costs_and_potentials; scripts/prepare_network.py:modify_attribute
- change: national limits
  anchor: scripts/solve_network.py::add_CCL_constraints
  provenance: scripts/solve_network.py:add_CCL_constraints
- change: per-horizon profile switching
  anchor: scripts/add_brownfield.py::adjust_renewable_profiles
  provenance: scripts/add_brownfield.py:adjust_renewable_profiles
asserts:
- name: country-onwind-total
  variant: national minimum or maximum of onshore wind in one country
  check: n.generators.loc[(n.generators.carrier == 'onwind') & (n.generators.bus.map(n.buses.country)
    == '<CC>'), 'p_nom_opt'].sum() >= <min MW> * 0.999
  stage: solved
  note: fleet plus new build; 62040 MW for DE on the reference (no new onwind there)
- name: no-new-wind-or-solar
  variant: wind and solar held at today's capacity (no new build)
  check: not n.generators.loc[n.generators.carrier.isin(['onwind', 'solar', 'solar-hsat',
    'offwind-ac', 'offwind-dc', 'offwind-float']), 'p_nom_extendable'].any()
  stage: prepared
  note: false on the reference, which has one extendable generator per bus and carrier
data_dependencies:
- input: weather cutout (europe-2013-sarah3-era5 by default)
  required_for: wind speeds for profiles
  availability: retrieved from archive; other years per the weather-year method
- input: CORINE raster, optional LUISA, natura.tiff
  required_for: eligibility and setbacks
  availability: retrieved by the workflow; Europe only
- input: IRENA capacity statistics (powerplantmatching IRENASTAT)
  required_for: the existing fleet in myopic runs
  availability: exists by default
- input: cost row onwind
  required_for: capital cost, lifetime (30 years)
  availability: exists by default (process_cost_data)
---

## Approach

onwind is renewable and extendable by default. Eligible land is CORINE classes 12 to 29, 31 and 32, with artificial surfaces (classes 1 to 6) excluded plus a 1000 m setback and protected areas out, at 100 m. build_renewable_profiles turns it into hourly profiles and a potential per clustered region with the Vestas V112 3 MW turbine at 3 MW/km2. One extendable generator per region costs the onwind row (128,306 EUR/MW/a on nwe-power-50).

Existing fleet in a myopic run (nwe-power-50): IRENA statistics give yearly additions per country, spread over the country's regions by potential (not at plant sites) and kept as fixed vintages with a 30-year lifetime; Germany has 62.0 GW. The extendable 2030 generator per region has the potential left after the fleet; Germany builds no new onwind in the reference. Overnight runs force plant-level data into the extendable generators instead (estimate_renewable_capacities). A turbine given as a dict of year to turbine yields one profile per year, switched per horizon in myopic runs.

## Mechanism

determine_availability_matrix (CORINE include-codes, buffered exclusion codes, natura, LUISA) -> build_renewable_profiles (profile_onwind.nc: profile, p_nom_max per bus and class) -> compose_network: attach_wind_and_solar, add_existing_baseyear (vintages, first myopic horizon), adjust_renewable_capacity_limits (potential minus fleet), adjustments last -> solve_network (add_CCL_constraints when CCL is on; the limits file is solving.agg_p_nom_limits.file).

## Not covered

No wake losses or hub-height adjustment beyond the power curve and one scalar; one turbine per carrier, and a second carrier has no shared land budget. No setbacks from single objects (roads, buildings, radar), no noise or visual constraints, no repowering at old sites. min_p_max_pu and min_p_nom_max are read in build_renewable_profiles but absent from the default config (code default 0).
