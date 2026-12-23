---
id: site-investment
title: Investment at one site
question: 'Does an investment at one site pay off at the energy and carbon prices the
  system model projects: a heat pump or an electrode boiler in place of gas boilers,
  or another on-site asset that buys and sells at prices it does not move? The investor''s
  own appraisal (net present value, payback, return) over the asset''s life.

  '
when_to_use:
- should our plant replace its gas boilers with a heat pump or an electrode boiler
- does electrifying process heat at one site pay off
- investment appraisal, net present value or payback of one on-site asset
- what do the modelled power, gas and carbon prices mean for one company's investment
- a single asset that takes energy prices as given and does not change them
analysis: investor-appraisal
quantities:
- id: site-electricity-price
  role: what the site pays for power before charges, step by step through the year,
    at the model region nearest to it
  across:
  - horizon
  - weather_year
- id: gas-price
  role: the fuel the investment displaces
  across:
  - horizon
- id: carbon-price
  role: what a tonne of CO2 from the gas boilers costs
  across:
  - horizon
  - weather_year
user_inputs:
- kind: text
  key: site_location
  question: Where is the site?
  hint: A town or a postcode is enough. It picks the model region whose prices the
    site pays.
- kind: number
  key: site_heat
  question: How much steam does the site need?
  hint: The average heat demand, around the clock.
  default: 40
  unit: MW
- kind: number
  key: site_boiler_eff
  question: How efficient are the gas boilers the site has today?
  hint: Heat out per gas in, on the lower heating value.
  default: 90
  unit: '%'
- kind: number
  key: site_electricity
  question: How much electricity does the site use today?
  hint: Network charges and their discounts are judged on the whole site, so the
    new load is added to these.
  fields:
  - name: energy
    label: Electricity use (MWh a year)
    default: 150000
  - name: peak
    label: Peak at the grid connection (MW)
    default: 19
- kind: number
  key: site_headroom
  question: How much spare capacity does the grid connection have?
  hint: Only the network operator knows for certain. Capacity beyond it costs a one-off
    contribution and can take years.
  default: 5
  unit: MW
- kind: choice
  key: options
  question: Which options should be appraised?
  hint: The first one picked is the one the verdict is about; all four are compared
    in one table anyway.
  multiple: true
  options:
  - value: hp_base
    label: Heat pump, running around the clock
    detail: Steam from waste heat, never switched off.
    default: true
  - value: hp_flex
    label: Heat pump, running when cheaper than gas
    detail: The same plant, switched off in the steps where gas is cheaper.
  - value: eb_flex
    label: Electrode boiler in cheap hours
    detail: Low cost, runs only when power is cheap enough.
  - value: hybrid
    label: Heat pump plus electrode boiler
    detail: Both electric units, gas for what is left.
- kind: number
  key: hp_size
  question: How much steam should the heat pump supply?
  default: 20
  unit: MW
- kind: number
  key: hp_cop
  question: How efficient is the heat pump?
  hint: Heat out per electricity in, for lifting waste heat of about 60 °C to steam
    of about 140 °C. A vendor quote replaces the catalogue value.
  default: 2.3
  presets:
  - value: 1.8
    tag: cautious
  - value: 2.3
  - value: 3.0
    tag: optimistic
  source: Danish Energy Agency technology data for industrial process heat, 2025
- kind: number
  key: hp_capex
  question: What does the heat pump cost, installed?
  hint: Per kW of steam output.
  default: 1950
  presets:
  - value: 1200
    tag: optimistic
  - value: 1950
  - value: 2800
    tag: cautious
  unit: EUR/kW
  source: Danish Energy Agency technology data for industrial process heat, 2025
- kind: number
  key: start_year
  question: In which year would it start operating?
  hint: The investment is paid the year before.
  default: 2028
- kind: number
  key: network_charge
  question: Which electricity network charge does the site pay?
  hint: 'The default is a German value of 2026: high voltage, Westnetz area, with
    the federal subsidy to transmission charges. From 2030 the same sheet without
    the subsidy applies.'
  fields:
  - name: capacity
    label: Capacity charge (EUR per kW and year)
    default: 122.22
  - name: energy
    label: Energy charge (EUR/MWh)
    default: 2.3
  source: Westnetz price sheet for electricity, January 2026
- kind: choice
  key: band_rule
  question: Does the site keep its discount for steady network use?
  hint: 'German rule (section 19(2) StromNEV): 20, 15 or 10 % of the network charge
    is paid at 7,000, 7,500 or 8,000 full-load hours. A unit that runs only in cheap
    hours lowers the site''s hours.'
  options:
  - value: current
    label: Ends after 2031
    detail: As in the draft reform of the rule.
    default: true
  - value: kept
    label: Stays for the asset's life
  - value: none
    label: No discount
- kind: number
  key: levy_relief
  question: Which levies does the site pay on electricity?
  hint: 'German values of 2027: combined heat and power, offshore grid and section
    19 levies, with the relief for electricity-intensive industry or without it.'
  default: 2.6
  presets:
  - value: 2.6
    tag: with relief
  - value: 16
    tag: without relief
  unit: EUR/MWh
  source: section 31 of the German Energy Financing Act
- kind: number
  key: el_tax
  question: Which electricity tax does the site pay?
  hint: In Germany manufacturing pays the EU minimum, permanently since 2026; the
    standard rate is 20.5 EUR/MWh.
  default: 0.5
  presets:
  - value: 0.5
    tag: manufacturing
  - value: 20.5
    tag: standard rate
  unit: EUR/MWh
  source: section 9b of the German Electricity Tax Act
- kind: number
  key: gas_charges
  question: What does the site pay on top of the gas price?
  hint: 'German values of 2026: the Westnetz network charge for about 350 GWh a year,
    assumed to rise by 4 % a year, and the energy tax after the relief for manufacturing.'
  fields:
  - name: network
    label: Network charge (EUR/MWh)
    default: 4.2
  - name: tax
    label: Energy tax (EUR/MWh)
    default: 4.12
  source: Westnetz price sheet for gas, 2026; section 54 of the German Energy Tax Act
- kind: choice
  key: carbon_mode
  question: Which carbon price should the appraisal use?
  hint: The model run's value is what its emissions cap makes a tonne worth, not a
    forecast; in later years it is several times a market outlook.
  options:
  - value: model
    label: As in the model run
    default: true
  - value: market
    label: A market outlook
    detail: 90 EUR/t in 2026, 100 in 2030, 180 in 2040.
  - value: cap
    label: The model run's value, never above a cap
- kind: number
  key: carbon_cap
  question: At which carbon price is the cap?
  hint: Read only when the carbon price is capped.
  default: 150
  presets:
  - value: 100
  - value: 150
  unit: EUR/t
- kind: choice
  key: support
  question: Which public support applies?
  hint: 'German and EU schemes of 2026. They cannot be combined.'
  options:
  - value: none
    label: None
  - value: grant
    label: Investment grant
    detail: A share of the plant cost, at most 20 million EUR.
    default: true
  - value: auction
    label: EU heat auction
    detail: 130 EUR per tonne of CO2 avoided, for five years.
- kind: number
  key: support_grant
  question: Which share of the plant cost does the grant pay?
  hint: Read only for the investment grant.
  default: 30
  presets:
  - value: 15
  - value: 30
  - value: 40
  unit: '%'
  source: German federal programme for energy and resource efficiency in industry,
    module 4
- kind: number
  key: wacc
  question: Which cost of capital does the investor apply?
  hint: Real and after tax.
  default: 6
  presets:
  - value: 4
  - value: 6
  - value: 9
  unit: '%'
- kind: number
  key: hurdle_payback
  question: What is the longest payback the investor accepts?
  default: 7
  unit: years
- kind: number
  key: loan
  question: How is the investment financed?
  hint: The loan decides the return on equity and the debt cover, not the net present
    value.
  fields:
  - name: share
    label: Loan share of the net investment (%)
    default: 60
  - name: rate
    label: Real interest (%)
    default: 3
  - name: tenor
    label: Years
    default: 10
- kind: number
  key: tax
  question: Which tax rate applies to the profit?
  default: 30
  unit: '%'
deliverables:
- id: verdict
  kind: table
  title: Verdict
  shows: 'whether the investment pays: net present value, payback against the investor''s
    limit, return and CO2 avoided, under one sentence that says yes or no'
  quantities:
  - site-electricity-price
  - gas-price
  - carbon-price
  file: analysis/results/verdict.csv
  columns:
  - metric
  - value
  - unit
  - note
- id: cash_flow
  kind: figure
  title: Money back over the years
  shows: the running total of the discounted cash flow, one line per case; where a
    line crosses zero the investment has paid back
  file: analysis/results/cash_flow.csv
  chart:
    form: line
    query:
      x: year
      series: case_label
      value: running_total_eur_m
      title: Money back over the years
      unit: million EUR
- id: steam_cost
  kind: figure
  title: Cost of a MWh of steam by route
  shows: 'what a MWh of steam costs by route in four years: energy, network charges,
    taxes, carbon and the plant itself'
  file: analysis/results/steam_cost.csv
  chart:
    form: stacked_bar
    query:
      x: route_label
      series: component
      value: eur_per_mwh
      title: Cost of a MWh of steam by route
      unit: EUR/MWh
    facet: year
- id: options
  kind: table
  title: The options side by side
  shows: every option against gas boilers only
  file: analysis/results/options.csv
  columns:
  - option_label
  - capex_net_eur_m
  - npv_eur_m
  - irr
  - payback_years
  - electrified_share
  - co2_avoided_kt
- id: price_outlook
  kind: figure
  title: Electricity price at the site
  shows: the yearly mean of the electricity price at the site by model year, one line
    per run
  quantities:
  - site-electricity-price
  file: analysis/results/price_outlook.csv
  chart:
    form: line
    query:
      x: model_year
      series: run
      value: electricity_mean
      title: Electricity price at the site
      unit: EUR/MWh
- id: carbon_price
  kind: figure
  title: Carbon price paid
  shows: the carbon price by year in the model run, in the market outlook and as the
    appraisal uses it
  quantities:
  - carbon-price
  file: analysis/results/carbon_price.csv
  chart:
    form: line
    query:
      x: year
      series: view
      value: eur_per_t
      title: Carbon price paid
      unit: EUR/t
- id: sensitivity
  kind: figure
  title: What moves the result
  shows: the change in net present value when one assumption moves to its low or high
    side
  file: analysis/results/sensitivity.csv
  chart:
    form: bar
    query:
      x: lever
      series: side
      value: delta_eur_m
      title: What moves the result
      unit: million EUR
- id: runs_used
  kind: table
  title: Runs behind the numbers
  shows: which solved run and model year each price came from, as a matrix of runs
    by model year
  file: analysis/results/runs_used.csv
  columns:
  - run
  - weather_year
  - model_year
  - status
- id: not_shown
  kind: table
  title: What the numbers do not show
  shows: 'the checks the appraisal cannot settle: the peak draw against the spare
    connection, the highest price step, the gas price range, the model''s carbon price
    against the market'
  file: analysis/results/not_shown.csv
  columns:
  - item
  - value
  - note
---

## Concept

One site is small against the energy system. It pays the electricity, gas and carbon
prices the system produces and does not move them, so the question needs no model run
of its own: the prices are read from runs that are already solved, at the region the
site sits in, for every planning year and weather year there is. What is left is the
investor's own calculation on the site's figures: what the plant costs, what it saves
year by year against carrying on as today, and whether that pays back within the
investor's limits. The charges, taxes and support between the wholesale price and the
bill decide as much as the prices do, and they are the user's to confirm.
