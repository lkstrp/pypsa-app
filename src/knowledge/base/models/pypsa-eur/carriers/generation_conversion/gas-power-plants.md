---
out_of_box:
  provenance: scripts/build_powerplants.py:replace_natural_gas_technology; scripts/add_electricity.py:attach_conventional_generators;
    scripts/add_electricity.py:retire_powerplants; scripts/process_cost_data.py:prepare_costs;
    scripts/prepare_network.py:add_emission_prices; scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
levers:
- key: costs.emission_prices
  effect: 'Carbon price added to the marginal cost of every emitting generator: enable,
    co2 (one value, or a dict by year, EUR/t), dynamic (monthly price series). The
    per-year dict is applied only in power-only runs under overnight or myopic foresight.'
  default: '{enable: false, co2: 0.0, dynamic: false}; nwe-power-50 sets enable true,
    co2 {2030: 100}'
  provenance: config/config.default.yaml:emission_prices; scripts/prepare_network.py:add_emission_prices
- key: costs.overwrites
  effect: 'Overrides cost-table values, shape {attribute: {technology: value}}, e.g.
    {fuel: {gas: 40}} (EUR/MWh_th). The fuel price of OCGT and CCGT is copied from
    the gas row afterwards, so set fuel on gas, coal, lignite, oil or uranium, never
    on OCGT or CCGT. Deprecated in favour of costs.custom_cost_fn, still applied.'
  default: '{}'
  provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
- key: costs.custom_cost_fn
  effect: CSV of cost overrides by planning_horizon, technology, parameter, value,
    unit (the non-deprecated path; a missing technology is added).
  default: data/custom_costs.csv
  provenance: config/config.default.yaml:custom_cost_fn; scripts/process_cost_data.py:overwrite_costs
- key: electricity.conventional_carriers
  effect: Which existing thermal fleets enter the network (nuclear, oil, OCGT, CCGT,
    coal, lignite, geothermal, waste, biomass); removing one removes it in every country.
  default: '[nuclear, oil, OCGT, CCGT, coal, lignite, geothermal, waste, biomass]'
  provenance: config/config.default.yaml:conventional_carriers; scripts/add_electricity.py:attach_conventional_generators
- key: electricity.extendable_carriers.Generator
  effect: Generator carriers the model may build; OCGT and CCGT by default, nuclear,
    coal, lignite and oil only when added. A new list replaces the old one.
  default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
    CCGT]'
  provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_conventional_generators
- key: electricity.powerplants_filter
  effect: 'A pandas query on the plant list (columns Country as two-letter code, Fueltype
    Hard Coal, Lignite, Natural Gas, Nuclear, Oil, Bioenergy, Hydro..., Technology,
    DateIn, DateOut, Capacity, Name); rows it rejects never enter the run.'
  default: (DateOut > 2025 or DateOut != DateOut) and (DateIn < 2026 or DateIn != DateIn)
  provenance: config/config.default.yaml:powerplants_filter; scripts/build_powerplants.py:add_custom_powerplants
- key: electricity.custom_powerplants
  effect: true adds every row of the custom plant file, a query string adds the rows
    it selects, false none.
  default: 'false'
  provenance: config/config.default.yaml:custom_powerplants; scripts/build_powerplants.py:add_custom_powerplants
- key: electricity.everywhere_powerplants
  effect: Fuel types (e.g. Natural Gas, Nuclear) seeded as zero-size plants at every
    substation, so new build is possible everywhere.
  default: '[]'
  provenance: config/config.default.yaml:everywhere_powerplants; scripts/build_powerplants.py:add_everywhere_powerplants
- key: existing_capacities.default_power_lifetime
  effect: Lifetime in years for a plant without DateOut in myopic retirement (nuclear
    60, CCGT 35, OCGT 35); others fall back to the cost table's lifetime, else 30.
  default: '{nuclear: 60, CCGT: 35, OCGT: 35}'
  provenance: config/config.default.yaml:default_power_lifetime; scripts/add_electricity.py:retire_powerplants
- key: conventional
  effect: 'Per-carrier generator attributes, {<carrier>: {<attribute>: value}}, a
    number or a CSV path per country (nuclear p_max_pu reads data/nuclear_p_max_pu.csv);
    plus unit_commitment, dynamic_fuel_price, fuel_price_rolling_window.'
  default: '{unit_commitment: false, dynamic_fuel_price: false, nuclear: {p_max_pu:
    data/nuclear_p_max_pu.csv}}'
  provenance: config/config.default.yaml:conventional; scripts/add_electricity.py:attach_conventional_generators
- key: solving.constraints.CCL
  effect: Per-country minimum and maximum of new-build capacity per carrier from the
    file under solving.agg_p_nom_limits; it binds extendable generators only, not
    the existing fleet.
  default: 'false'
  provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
- key: electricity.gaslimit_enable
  effect: A cap on gas burnt in power plants (electricity.gaslimit, MWh_th).
  default: 'false'
  provenance: config/config.default.yaml:gaslimit_enable; scripts/prepare_network.py:add_gaslimit
- key: co2_budget
  effect: A CO2 cap per horizon; nwe-power-50 clears it (relative false, upper and
    lower empty) and prices carbon instead.
  default: relative caps 2020 to 2050
  provenance: config/config.default.yaml:co2_budget; scripts/prepare_network.py:apply_co2_budget_constraints
- key: existing_capacities.phase_outs
  effect: National phase-out years for carriers, applied under perfect foresight only;
    ignored with a warning under overnight and myopic foresight.
  default: '[DE nuclear 2022, BE 2025, ES 2027]'
  provenance: config/config.default.yaml:phase_outs; scripts/compose_network.py:apply_phase_outs
- key: sector.conventional_generation
  effect: 'Sector runs only, greenfield power plant Links per node ({OCGT: gas, CCGT:
    gas}; coal, oil or nuclear with uranium when added).'
  default: '{OCGT: gas, CCGT: gas}'
  provenance: config/config.default.yaml:conventional_generation; scripts/prepare_sector_network.py:add_generation
boundary:
# --- prices ---
- variant: set the carbon price
  how: config
  config:
    costs.emission_prices.co2.<year>: <EUR per t>
  note: 'Tested on nwe-power-50 (2026-12-08, 130 EUR/t): the reference already prices
    carbon at 100 EUR/t for 2030 with enable true, so the change is the one year key.
    Every emitting generator''s marginal cost moves by price times emission intensity
    over efficiency. A single number (costs.emission_prices.co2: <price>) works too'
- variant: set a fuel price (gas, coal, lignite, oil, uranium)
  how: config
  config:
    costs.overwrites.fuel.<fuel>: <EUR per MWh_th>
  note: 'Tested on nwe-power-50 (2026-12-09, gas 40 EUR/MWh): CCGT marginal cost 92.5
    to 113.4 EUR/MWh, coal unchanged; the solve builds 15 GW more onshore wind and 15
    GW more solar, prices rise 2 to 7 EUR/MWh (DE 70.6 to 75.5), system cost 40.8 to
    44.3 bn EUR/a. Set it on the fuel row (gas, coal, lignite, oil, uranium): OCGT and CCGT take
    the gas price from there, and a value set on OCGT or CCGT is overwritten. One price
    for all countries and hours; a deprecation warning in the log is expected. The
    same row in data/custom_costs.csv (data edit) is the path without the warning'
- variant: monthly fuel prices from commodity data
  how: config
  config:
    conventional.dynamic_fuel_price: true
  note: World Bank monthly prices, smoothed by conventional.fuel_price_rolling_window
- variant: change a plant cost or efficiency assumption
  how: config
  config:
    costs.overwrites.<attribute>.<technology>: <value>
  note: e.g. investment, FOM, VOM, efficiency, lifetime of CCGT or nuclear; CO2 intensity
    is not an overwrite attribute (custom_costs.csv)
# --- the existing fleet ---
- variant: what the existing fleet is in the run's year
  how: config
  note: 'In a power-only myopic run plants retire on their own before the horizon:
    DateOut, else DateIn plus existing_capacities.default_power_lifetime, else the
    cost table''s lifetime, else 30 years. In nwe-power-50 (2030) that removes about
    18 GW of hard coal, 7 GW of lignite, 3 GW of nuclear, 7 GW of oil and about 40
    GW of gas from the plant list; Germany keeps 15.5 GW hard coal and 14.2 GW lignite,
    Poland 10.2 and 6.5, France 63 GW nuclear. Existing gas enters as extendable CCGT/OCGT
    with a floor at today''s size'
- variant: one country exits coal (or another fuel)
  how: config
  config:
    electricity.powerplants_filter: (DateOut > 2025 or DateOut != DateOut) and (DateIn
      < 2026 or DateIn != DateIn) and not (Country == '<CC>' and Fueltype in ['Hard
      Coal', 'Lignite'])
  note: 'Tested on nwe-power-50 (2026-12-09, DE): German hard coal and lignite 29.7
    GW to 0, Poland''s 16.7 GW unchanged, system cost 40.8 to 41.7 bn EUR/a. Tell the
    user first what retires on its own by the run''s year (entry above) and that this
    removes what is left. Keep the default query and append the clause; Country is the two-letter code,
    Fueltype is Hard Coal, Lignite, Natural Gas, Nuclear or Oil. Only that country''s
    plants leave; nothing new of that fuel is built (coal is not extendable). Do not
    use conventional_carriers for one country: it removes the fuel everywhere'
- variant: a fuel out everywhere
  how: config
  config:
    electricity.conventional_carriers: [nuclear, oil, OCGT, CCGT, geothermal, waste,
      biomass]
  note: the default list without the fuel(s) going (here coal and lignite); write
    the whole list
- variant: keep a plant running past its retirement date
  how: edit
  edit:
  - file: data/custom_powerplants.csv
  note: no lifetime-extension key; filter the plant out with powerplants_filter (by
    Name) and add it back as a custom row with a later DateOut and electricity.custom_powerplants
    selecting it, or raise existing_capacities.default_power_lifetime for plants without
    DateOut
- variant: add a named plant at a place
  how: edit
  edit:
  - file: data/custom_powerplants.csv
  config:
    electricity.custom_powerplants: Name == '<name>'
  note: 'Tested on nwe-power-50 (2026-12-09, 800 MW CCGT near Cologne, 50.94 N 6.96
    E, DateIn 2028): Germany''s CCGT floor (p_nom_min) rises by exactly 800 MW at the
    nearest bus; in this run existing gas is the floor of the extendable CCGT there,
    not a separate plant. Append one row, columns as the file has them: an index of your own, Name,
    Fueltype (Natural Gas, Hard Coal, Lignite, Nuclear, Oil), Technology (CCGT or OCGT
    for gas), Set PP, Country (two-letter), Capacity (MW), Efficiency, DateIn (not after
    the run''s year), lat, lon. The plant joins the bus nearest its coordinates. Cite
    the config key'
- variant: availability or minimum load of a fuel's plants
  how: config
  config:
    conventional.<carrier>.<attribute>: <value>
  note: 'Tested on nwe-power-50 (2026-12-09, conventional.coal.p_min_pu 0.3): every
    coal generator''s p_min_pu goes from 0 to 0.3 on the composed network. Or conventional.nuclear.p_max_pu
    0.8; a CSV path gives a value per country (the nuclear default)'
- variant: availability of a fuel's plants in one country only
  how: edit
  edit:
  - file: data/nuclear_p_max_pu.csv
  config:
    conventional.nuclear.p_max_pu: <path of the copy>
  note: 'The table has one row per country and one column per year, and the run reads
    the column of its weather year (the year of the first snapshot: 2013 in nwe-power-50),
    not of its planning year. A table without that year is read at its last column
    without a message, which moves every other country too (run of 2026-12-23: a table
    with the one column 2030 changed Belgium, Britain, Switzerland and the Netherlands).
    So keep every column: copy the table under a name of the study, set the country''s
    row to the value in every column, and point the key at the copy. Tested on nwe-power-50
    (2026-12-23, France 0.70): the eleven French nuclear generators go from 0.76 to
    0.70, no other generator moves. A country without a row keeps 1.0. Another carrier
    or attribute takes a table of the same form under its own key (conventional.coal.p_max_pu)'
- variant: unit commitment (ramping, minimum up and down times, start-up cost)
  how: config
  config:
    conventional.unit_commitment: true
  note: values per carrier from data/unit_commitment.csv (OCGT, CCGT, coal, lignite,
    nuclear; edit there, data edit); solved as linearised unit commitment, slower
# --- new build ---
- variant: allow new nuclear, coal or oil plants
  how: config
  config:
    electricity.extendable_carriers.Generator: [solar, solar-hsat, onwind, offwind-ac,
      offwind-dc, offwind-float, OCGT, CCGT, nuclear]
  note: 'Tested on nwe-power-50 (2026-12-09, nuclear): the 19 buses with nuclear today
    become extendable with today''s 77 GW as the floor, and at the 2030 cost (about
    950 kEUR/MW/a) the solve builds no new nuclear: say so before the run, and offer
    a lower cost (costs.overwrites.investment.nuclear) as the sensitivity. The default
    list plus the carrier, written whole; candidates sit only where plants of that carrier
    exist unless everywhere_powerplants seeds them'
- variant: new plants allowed at every bus
  how: config
  config:
    electricity.everywhere_powerplants: [<Fueltype>]
  note: e.g. [Nuclear] or [Natural Gas], with the carrier extendable
- variant: small modular reactors
  how: config
  config:
    electricity.extendable_carriers.Generator: [solar, solar-hsat, onwind, offwind-ac,
      offwind-dc, offwind-float, OCGT, CCGT, nuclear]
    costs.overwrites.investment.nuclear: <EUR per kW>
  note: nuclear with SMR costs (and everywhere_powerplants [Nuclear] for siting); a
    distinct SMR carrier needs its own cost row in custom_costs.csv (call it nuclear-SMR,
    since SMR is steam methane reforming in the cost table) and code (data edit and code edit)
- variant: a national floor or cap on new capacity of a carrier
  how: edit
  edit:
  - file: data/agg_p_nom_minmax.csv
  config:
    solving.constraints.CCL: true
  note: binds the extendable capacity only; the existing fleet counts when solving.agg_p_nom_limits.include_existing
    is true. For coal, nuclear or oil the carrier must be extendable. Cite the config
    key
- variant: limit gas burnt for power
  how: config
  config:
    electricity.gaslimit_enable: true
    electricity.gaslimit: <MWh_th>
# --- sector runs only ---
- variant: power plants in a sector run
  how: out_of_reach
  nearest: the fleet and price entries above, in a power-only run
  note: sector runs build OCGT/CCGT as Links from gas buses (sector.conventional_generation),
    nuclear from a uranium bus under myopic foresight, coal with capture via sector.coal_cc;
    none of these acts in nwe-power-50
- variant: national phase-out years as a table
  how: out_of_reach
  nearest: one country exits coal (powerplants_filter)
  note: existing_capacities.phase_outs acts only under perfect foresight
# --- not here ---
- variant: retrofit gas turbines to hydrogen or coal plants with capture
  how: out_of_reach
  nearest: the H2 turbine of sector runs, a new asset
- variant: per-plant outage schedules
  how: out_of_reach
  nearest: availability of a fuel's plants (one static value per carrier or country)
- variant: regional fuel supply (mines, terminals, pipelines) in a power-only run
  how: out_of_reach
  nearest: set a fuel price
where:
- change: plant list, gas relabelling, custom and everywhere plants, the filter
  anchor: scripts/build_powerplants.py (rule build_powerplants)
  provenance: scripts/build_powerplants.py:add_custom_powerplants; scripts/build_powerplants.py:add_everywhere_powerplants
- change: fleet attachment, retirement before the horizon, per-carrier attributes
  anchor: scripts/add_electricity.py::attach_conventional_generators / retire_powerplants
    (inside compose_network)
  provenance: scripts/add_electricity.py:attach_conventional_generators; scripts/add_electricity.py:retire_powerplants
- change: fuel prices and cost overrides
  anchor: scripts/process_cost_data.py::prepare_costs / overwrite_costs
  provenance: scripts/process_cost_data.py:prepare_costs; scripts/process_cost_data.py:overwrite_costs
- change: carbon price, gas limit, CO2 cap
  anchor: scripts/prepare_network.py::main (add_emission_prices, add_gaslimit, apply_co2_budget_constraints)
  provenance: scripts/prepare_network.py:add_emission_prices; scripts/prepare_network.py:add_gaslimit
- change: national capacity limits
  anchor: scripts/solve_network.py::add_CCL_constraints
  provenance: scripts/solve_network.py:add_CCL_constraints
asserts:
- name: country-fuel-out
  variant: one country exits coal (or another fuel)
  check: n.generators.loc[(n.generators.carrier.isin(['coal', 'lignite'])) & (n.generators.bus.map(n.buses.country)
    == '<CC>'), 'p_nom'].sum() == 0
  stage: prepared
  note: put the country code in place; 29.7 GW for DE on the reference
- name: named-plant-added
  variant: add a named plant at a place
  check: n.generators.loc[n.generators.carrier == '<carrier>', 'p_nom_min'].sum() >
    <reference sum>
  stage: prepared
  note: gas enters as extendable with a floor, so the floor of the carrier rises by
    the plant's MW
data_dependencies:
- input: powerplantmatching plant list (retrieved), data/custom_powerplants.csv
  required_for: the existing fleet and added plants
  availability: retrieved by the workflow; custom rows are the user's
- input: technology-data cost rows (OCGT, CCGT, coal, lignite, oil, nuclear, gas, uranium)
  required_for: costs, efficiencies, lifetimes, fuel prices
  availability: exists by default (process_cost_data)
- input: data/unit_commitment.csv, data/nuclear_p_max_pu.csv, data/agg_p_nom_minmax.csv
  required_for: unit commitment, nuclear availability, national limits
  availability: exists in the repo
---

## Approach

Thermal plants (gas, coal, lignite, oil, nuclear) come from the powerplantmatching plant list, filtered by electricity.powerplants_filter, mapped to the nearest bus and aggregated per bus and carrier. Gas plants are relabelled CCGT or OCGT. In a power-only run they are Generators: OCGT and CCGT are extendable from today's size (a floor), the other carriers are fixed unless made extendable. Marginal cost is VOM plus fuel price over efficiency plus the carbon price times emission intensity over efficiency; the fuel price of OCGT and CCGT is the gas row's. nwe-power-50 prices carbon at 100 EUR/t for 2030 and has no CO2 cap.

Under myopic foresight a power-only run retires plants before the horizon on its own (retire_powerplants): a plant leaves when DateOut, or DateIn plus its lifetime, falls before the run's year. That is why the 2030 fleet is smaller than today's plant list (numbers in the first fleet entry). Phase-out tables (existing_capacities.phase_outs) act only under perfect foresight; a country's exit in a myopic run is a filter clause.

Nuclear availability is derated per country from data/nuclear_p_max_pu.csv. Small modular reactors have no carrier of their own: they are nuclear with other costs. Sector runs (not nwe-power-50) turn the plants into Links on fuel buses with supply, a uranium supply generator included.

## Mechanism

build_powerplants (plant list, filter, custom rows) -> compose_network: add_electricity (attach_conventional_generators, retire_powerplants, costs from process_cost_data) -> prepare_network (emission price, gas limit, CO2 cap, adjustments) -> solve_network (CCL limits, unit commitment).

## Not covered

No lifetime-extension key, no per-plant outage schedule, no hydrogen retrofit of gas turbines, no capture retrofit of existing coal plants, no distinct SMR carrier, cost row or integer unit sizes (SMR in the cost table and the configs is steam methane reforming), no regional fuel supply in a power-only run (fuel is unlimited at its price). Unit commitment values are per carrier Europe-wide. CCL limits bind new build, not the fleet.
