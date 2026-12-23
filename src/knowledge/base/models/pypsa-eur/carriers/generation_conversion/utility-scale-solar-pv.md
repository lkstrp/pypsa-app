---
out_of_box:
  provenance: scripts/add_electricity.py:attach_wind_and_solar; scripts/determine_availability_matrix.py:ExclusionContainer;
    scripts/build_renewable_profiles.py:capacity_per_sqkm; scripts/process_cost_data.py:solar-utility;
    scripts/solve_network.py:add_solar_potential_constraints; scripts/add_existing_baseyear.py:add_existing_renewables;
    scripts/add_brownfield.py:adjust_renewable_profiles
levers:
- key: electricity.renewable_carriers
  effect: Which carriers exist; solar (fixed tilt) and solar-hsat (single-axis tracking)
    by default. A list replaces the default.
  default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, hydro]'
  provenance: config/config.default.yaml:renewable_carriers; rules/build_electricity.smk:input_profile_tech
- key: electricity.extendable_carriers.Generator
  effect: Which carriers the model may build. A list replaces the default, never adds
    to it. A carrier left out keeps its fixed vintages and builds nothing.
  default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
    CCGT] (nwe-power-50 keeps it)'
  provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_wind_and_solar
- key: renewable.solar.capacity_per_sqkm
  effect: MW per km2 of eligible land; scales the potential (solar-hsat has its own
    key, 4.43; their ratio weights the joint land constraint).
  default: '5.1'
  provenance: config/config.default.yaml:capacity_per_sqkm; scripts/build_renewable_profiles.py:capacity_per_sqkm
- key: renewable.solar.corine
  effect: CORINE classes eligible for PV, a plain include-list (same key under solar-hsat);
    no water classes by default.
  default: '[1..20, 26, 31, 32]'
  provenance: config/config.default.yaml:corine; scripts/determine_availability_matrix.py:grid_codes
- key: renewable.solar.natura
  effect: true excludes protected areas.
  default: 'true'
  provenance: config/config.default.yaml:natura; scripts/determine_availability_matrix.py:natura
- key: renewable.solar.luisa
  effect: LUISA 50 m land-cover codes as an alternative or addition to CORINE, or false.
  default: 'false'
  provenance: config/config.default.yaml:luisa; scripts/determine_availability_matrix.py:luisa
- key: renewable.solar.resource.orientation
  effect: Panel slope and azimuth of the atlite pv conversion.
  default: '{slope: 35.0, azimuth: 180.0}'
  provenance: config/config.default.yaml:orientation; scripts/build_renewable_profiles.py:resource
- key: renewable.solar-hsat.resource.tracking
  effect: Tracking mode of solar-hsat (solar has none).
  default: horizontal
  provenance: config/config.default.yaml:tracking; scripts/build_renewable_profiles.py:resource
- key: renewable.solar.resource_classes
  effect: Capacity-factor bins per region, one generator each ('bus bin carrier').
  default: '1'
  provenance: config/config.default.yaml:resource_classes; scripts/build_renewable_profiles.py:resource_classes
- key: renewable.solar.correction_factor
  effect: Multiplier on the capacity-factor series.
  default: '1.0'
  provenance: config/config.default.yaml:correction_factor; scripts/build_renewable_profiles.py:correction_factor
- key: renewable.solar.clip_p_max_pu
  effect: Capacity factors below this are set to 0.
  default: '0.01'
  provenance: config/config.default.yaml:clip_p_max_pu; scripts/build_renewable_profiles.py:clip_p_max_pu
- key: renewable.solar.cutout
  effect: Weather cutout; 'default' is atlite.default_cutout (europe-2013-sarah3-era5).
  default: default
  provenance: config/config.default.yaml:default_cutout; rules/common.smk:input_cutout
- key: electricity.estimate_renewable_capacities
  effect: Overnight runs only, the existing fleet from powerplantmatching plants (or
    IRENA totals) forced in as p_nom and p_nom_min. Myopic runs (nwe-power-50) skip
    it and add IRENA vintages in add_existing_baseyear.
  default: '{enable: true, from_powerplantmatching: true, from_irenastat: false, year:
    2024, expansion_limit: false}'
  provenance: config/config.default.yaml:estimate_renewable_capacities; scripts/add_electricity.py:attach_renewable_powerplants
- key: solving.constraints.CCL
  effect: National minimum and maximum per carrier from the limits file; binds the
    extendable generators only.
  default: 'false'
  provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
- key: solving.agg_p_nom_limits
  effect: 'The limits file (file), whether the fixed fleet counts (include_existing),
    and agg_solar: true merges solar, solar-hsat and solar rooftop into one solar-all
    row.'
  default: '{agg_offwind: false, agg_solar: false, include_existing: false, file: data/agg_p_nom_minmax.csv}'
  provenance: config/config.default.yaml:agg_p_nom_limits; scripts/solve_network.py:add_CCL_constraints
- key: adjustments.electricity
  effect: 'Multiply (factor) or set (absolute) an attribute of every component of a
    carrier, {factor: {Generator: {<carrier>: {<attribute>: value}}}, absolute: false};
    applied last in compose_network.'
  default: 'false'
  provenance: config/config.default.yaml:adjustments; scripts/compose_network.py:maybe_adjust_costs_and_potentials
- key: costs.overwrites
  effect: 'Cost-table values, {attribute: {technology: value}} (deprecated, still
    applied). The solar capital cost is copied from solar-utility after the raw overwrites:
    set investment on solar-utility, or capital_cost on solar.'
  default: '{}'
  provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:prepare_costs
- key: costs.custom_cost_fn
  effect: CSV of cost rows by horizon, technology, parameter; adds a technology the
    cost table lacks (e.g. a floating-PV row).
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
    placeholder rows (DE minimums of 0.1 and 0.2 MW), which the fixed fleet already
    exceeds.
- variant: national minimum or maximum of solar in one country
  how: edit
  edit:
    file: data/agg_p_nom_minmax.csv
    place: country,carrier,,,,,,
  config:
    solving.constraints.CCL: true
    solving.agg_p_nom_limits.include_existing: true
  note: 'Values in MW per country and carrier, columns min and max per horizon (2030,
    2040, 2050); the run reads only its horizon''s pair. Replace the 2030 min (or max)
    of the row, e.g. DE,solar (shipped 0.2), or add a row (solar-hsat has none; with
    agg_solar true the row is solar-all). The limit binds the extendable generators;
    with include_existing the fixed fleet alive at the horizon (build_year + lifetime
    >= horizon) is subtracted from the bound, so the number is the national total (DE
    has 106.2 GW solar on nwe-power-50). Without it a minimum counts new build only.
    A maximum below the fleet stops new build; the fleet stays. Not under perfect foresight
    (the constraint asserts a horizon)'
- variant: wind and solar held at today's capacity (no new build)
  how: config
  config:
    electricity.extendable_carriers.Generator: [OCGT, CCGT]
  note: 'Tested on nwe-power-50 (2026-12-09): no new wind or solar (the reference
    built 127 GW), 4.6 GW more CCGT, system cost 40.8 to 46.3 bn EUR/a, prices up 11
    to 38 EUR/MWh (DE 70.6 to 91.2). The list replaces the default, so this freezes all wind and solar together.
    For solar alone write [onwind, offwind-ac, offwind-dc, offwind-float, OCGT, CCGT].
    Today in nwe-power-50 is the fixed vintages: IRENA yearly PV additions per country
    (rooftop included), spread over the regions by potential, in 5-year groups (build
    years 2000 to 2025), all on solar (DE 106.2 GW); solar-hsat has no fleet. The 2030
    generators stay with p_nom 0. Capacity whose 40-year lifetime ended before the
    horizon was dropped when composing; in later horizons vintages keep retiring and
    nothing replaces them'
- variant: solar cheaper or dearer
  how: config
  config:
    adjustments.electricity.factor.Generator.solar.capital_cost: <factor>
    adjustments.electricity.factor.Generator.solar-hsat.capital_cost: <factor>
    adjustments.electricity.absolute: false
  note: 'e.g. 0.8 for 20 % cheaper. Multiplies the annualised capital cost of every
    generator of the carrier in every country (a {year: factor} dict per horizon);
    fixed vintages are scaled too, which moves only the reported cost. Keep the carriers
    meant. The alternative is costs.overwrites keyed {attribute: {technology: value}}:
    investment of solar-utility (solar copies its cost from there) or capital_cost
    of solar; it rebuilds the cost table only'
- variant: less (or more) land per MW of solar
  how: config
  config:
    renewable.solar.capacity_per_sqkm: <MW per km2>
    renewable.solar-hsat.capacity_per_sqkm: <MW per km2>
  note: 'Defaults 5.1 and 4.43; scale both by the same factor, since their ratio weights
    solar-hsat in the joint land constraint. Only the carriers'' profiles rebuild
    (minutes; the same change on onshore wind took 7 minutes on z3 with the availability
    matrices from the cache). In a myopic run the new potential
    minus the fixed fleet is what can be built'
# --- siting and resource ---
- variant: stricter or looser siting (land classes, protected areas)
  how: config
  config:
    renewable.solar.corine: <list of CORINE codes>
    renewable.solar.natura: true
    renewable.solar.luisa: <list of LUISA codes or false>
  note: set the same keys under solar-hsat; corine is an include-list, write it whole
- variant: 'floating solar, as a screening: PV allowed on inland water at land-PV cost'
  how: config
  config:
    renewable.solar.corine: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17,
      18, 19, 20, 26, 31, 32, 40, 41]
  note: 'The default list plus CORINE 40 (water courses) and 41 (water bodies). The
    water cells become ordinary solar: no own carrier, cost or potential limit per reservoir,
    and the joint land constraint counts them as land. Sea surfaces stay out (solar
    is sited on onshore regions only). Rebuilds the solar profiles (hours)'
- variant: one PV variant only (solar or solar-hsat)
  how: config
  config:
    electricity.renewable_carriers: [solar, onwind, offwind-ac, offwind-dc, offwind-float,
      hydro]
    electricity.extendable_carriers.Generator: [solar, onwind, offwind-ac, offwind-dc,
      offwind-float, OCGT, CCGT]
  note: the joint land constraint then switches itself off (it needs both)
- variant: capacity-factor classes within a region
  how: config
  config:
    renewable.solar.resource_classes: <bins>
- variant: panel model improving per horizon (myopic)
  how: config
  config:
    renewable.solar.resource.panel: '<panel, or {year: panel}>'
  note: per-year profiles are picked by add_brownfield (adjust_renewable_profiles)
- variant: another weather year
  how: config
  config:
    atlite.default_cutout: <cutout>
    snapshots.start: <year>-01-01 00:00
    snapshots.end: <year>-12-31 23:00
  note: the full route is the weather-year method
# --- fleet and new carriers in code ---
- variant: correct the existing solar fleet of a myopic run
  how: edit
  edit:
    file: scripts/add_existing_baseyear.py
    place: add_existing_renewables
  note: the fleet is IRENA country totals spread by potential; custom_powerplants rows
    of fuel type Solar are dropped there. Overnight runs read plants instead (data/custom_powerplants.csv)
- variant: a distinct floating-PV carrier, or a third PV variant (east-west, agrivoltaics)
  how: out_of_reach
  nearest: 'floating solar, as a screening'
  note: 'needs a renewable.<name> block, the name added to the onshore tuple (onwind,
    solar, solar-hsat) in rules/build_electricity.smk, a cost row in data/custom_costs.csv
    and the carrier lists; a name starting solar- takes marginal cost, efficiency and
    lifetime from the solar row, capital cost from its own'
- variant: reservoir-only floating PV, colocation with hydro dams, PV at sea, bespoke
    siting rules
  how: out_of_reach
  nearest: 'floating solar, as a screening'
  note: no reservoir inventory, no link between hydro plants and solar siting, no route
    for PV to offshore regions
where:
- change: land eligibility (CORINE, LUISA, natura)
  anchor: scripts/determine_availability_matrix.py (rule determine_availability_matrix)
  provenance: scripts/determine_availability_matrix.py:grid_codes; rules/build_electricity.smk:determine_availability_matrix
- change: profile, potential, resource classes, panel per year
  anchor: scripts/build_renewable_profiles.py (rule build_renewable_profiles)
  provenance: scripts/build_renewable_profiles.py:resource_classes; rules/build_electricity.smk:build_renewable_profiles
- change: generator attachment (supcar prefix for cost attributes)
  anchor: scripts/add_electricity.py::attach_wind_and_solar
  provenance: scripts/add_electricity.py:attach_wind_and_solar; scripts/add_electricity.py:supcar
- change: existing fleet (myopic) and the potential left for new build
  anchor: scripts/add_existing_baseyear.py::add_existing_renewables; scripts/add_brownfield.py::adjust_renewable_capacity_limits
  provenance: scripts/add_existing_baseyear.py:add_existing_renewables; scripts/add_brownfield.py:adjust_renewable_capacity_limits
- change: solar cost rows (solar copied from solar-utility, hsat renamed)
  anchor: scripts/process_cost_data.py::prepare_costs
  provenance: scripts/process_cost_data.py:prepare_costs
- change: cost and potential adjustments
  anchor: scripts/compose_network.py (maybe_adjust_costs_and_potentials)
  provenance: scripts/compose_network.py:maybe_adjust_costs_and_potentials; scripts/prepare_network.py:modify_attribute
- change: joint solar land budget and national limits
  anchor: scripts/solve_network.py::add_solar_potential_constraints, ::add_CCL_constraints
  provenance: scripts/solve_network.py:add_solar_potential_constraints; scripts/solve_network.py:add_CCL_constraints
asserts:
- name: no-new-wind-or-solar
  variant: wind and solar held at today's capacity (no new build)
  check: not n.generators.loc[n.generators.carrier.isin(['onwind', 'solar', 'solar-hsat',
    'offwind-ac', 'offwind-dc', 'offwind-float']), 'p_nom_extendable'].any()
  stage: prepared
  note: false on the reference, which has one extendable generator per bus and carrier
- name: solar-capital-cost-scaled
  variant: solar cheaper or dearer
  check: abs(n.generators.loc[(n.generators.carrier == 'solar') & n.generators.p_nom_extendable,
    'capital_cost'].mean() / 48135.02 - <factor>) < 0.001
  stage: prepared
  note: 48135.02 EUR/MW/a on the reference (solar-hsat 55938.22)
data_dependencies:
- input: weather cutout (europe-2013-sarah3-era5 by default)
  required_for: all PV profiles
  availability: retrieved from archive; other years per the weather-year method
- input: CORINE raster, optional LUISA, natura.tiff
  required_for: land eligibility
  availability: retrieved by the workflow; Europe only
- input: IRENA capacity statistics (powerplantmatching IRENASTAT)
  required_for: the existing fleet in myopic runs
  availability: exists by default
- input: cost rows solar-utility, solar-utility single-axis tracking, solar-rooftop
  required_for: capital costs
  availability: exists by default (process_cost_data)
- input: floating-PV cost row; reservoir or water-body polygons
  required_for: a distinct floating-PV carrier, reservoir siting
  availability: absent
---

## Approach

Two utility-scale carriers, both renewable and extendable by default: solar (fixed tilt, slope 35, azimuth 180) and solar-hsat (horizontal single-axis tracking). Eligible land is an include-list of CORINE classes with protected areas out, at 100 m; the potential is 5.1 (solar) and 4.43 (solar-hsat) MW/km2 of it. Both carriers share the land: solve_network always adds solar + solar-hsat x 5.1/4.43 <= the region's potential when both exist. The capital cost of solar is copied from the solar-utility row (no rooftop blend); on nwe-power-50 it is 48,135 EUR/MW/a, solar-hsat 55,938.

Existing fleet in a myopic run (nwe-power-50): IRENA PV statistics, rooftop systems included, give yearly additions per country, spread over the regions by potential and kept as fixed vintages with a 40-year lifetime (Germany 106.2 GW). The extendable 2030 generator per region has the potential left after the fleet; Germany builds no new solar in the reference. Overnight runs force plant-level data into the extendable generators instead (estimate_renewable_capacities).

Floating solar has no carrier, cost row or code path. Adding CORINE water classes to the solar list (entry above) lets ordinary solar use inland water at land-PV cost; offwind-float is floating wind, unrelated.

## Mechanism

determine_availability_matrix (CORINE, LUISA, natura) -> build_renewable_profiles (profile, p_nom_max per bus and class) -> compose_network: attach_wind_and_solar, add_existing_baseyear (vintages, first myopic horizon), adjust_renewable_capacity_limits (potential minus fleet), adjustments last -> solve_network (joint solar land constraint; add_CCL_constraints when CCL is on). Costs from process_cost_data (prepare_costs).

## Not covered

No rooftop carrier in a power-only run (sector runs only, rooftop-distributed-solar); the fleet's rooftop share sits on solar. No east-west, dual-axis or agrivoltaic carrier: a new name needs a rule edit. No sub-region siting beyond resource classes. No floating-PV cost, reservoir inventory, hydro colocation or PV at sea. min_p_max_pu and min_p_nom_max are read in build_renewable_profiles but absent from the default config (code default 0).
