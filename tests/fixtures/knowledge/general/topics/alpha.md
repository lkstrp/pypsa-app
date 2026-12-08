---
id: alpha
title: Onshore wind expansion
question: How much onshore wind does the model build and where?
when_to_use:
- how much onshore wind does the model build
- why a region builds no onshore wind
quantities:
- id: system-cost
  role: what the build costs
  across: [horizon]
deliverables:
- id: capacity_mix
  kind: figure
  title: Capacity by carrier
  shows: the onshore wind build next to the other carriers
  preset: capacity_mix
- id: not_a_preset
  kind: figure
  title: No preset
  shows: a plot id with no preset
  preset: not_a_preset
---

## Concept

Onshore wind expansion is set by land eligibility, resource quality and cost.
