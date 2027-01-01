---
id: clean-procurement
title: Clean procurement
question: 'How can a large electricity consumer — a data centre, a hyperscale campus,
  a C&I site, an electrolyser — procure clean electricity, what does each procurement
  rule cost, and what does it build? The canonical comparison: how much more expensive
  is it to run a data centre on hourly-matched 98%-clean electricity than on an annual-matched
  100% renewable PPA, and which mix of wind, solar, batteries, long-duration storage
  and clean firm capacity does each rule buy. The RFNBO hourly-matching rule for green
  hydrogen is the sibling case — the same constraint algebra at a different grouping.

  '
when_to_use:
- how much more expensive is 24/7 hourly-matched clean power than a 100% renewable
  PPA
- run a data centre / hyperscale campus on carbon-free energy every hour, not on annual
  average
- CFE score / 24/7 CFE target for a large consumer
- hourly vs monthly vs annual matching — what does each rule cost and what does it
  build
- which mix of wind, solar, batteries, long-duration storage and clean firm does a
  procurement strategy buy
- additionality — must the procured supply be new capacity, and does it cut emissions
  or move them
- same bidding zone / deliverability / geographic correlation requirement
- guarantees of origin, RECs or certificates vs physical hourly matching
- RFNBO / delegated act hourly matching for an electrolyser
- who pays for strictness — what a matching rule does to everyone else's electricity
  price
- scope 2 / gCO2/kWh of a matched consumer's electricity
- corporate PPA or hourly PPA structure for a C&I load
analysis: null
quantities:
- id: electricity-price
- id: energy-balance
- id: system-cost
user_inputs: []
deliverables:
- id: price_duration
  kind: figure
  title: Price duration curve
  shows: 'who pays: the price duration curve of the run with the consumer beside the
    one without'
  quantities:
  - electricity-price
  recipe: bus-price-duration
- id: dispatch_weeks
  kind: figure
  title: Hourly balance
  shows: 'what serves the consumer: the hourly balance in selected weeks, with and
    without the consumer'
  quantities:
  - energy-balance
  recipe: dispatch-weeks
- id: compare_system_cost
  kind: figure
  title: System cost by carrier
  shows: 'what serving the consumer costs the system: system cost by carrier, one
    bar for the run with the consumer and one for the run without'
  quantities:
  - system-cost
  recipe: compare-system-cost
---
