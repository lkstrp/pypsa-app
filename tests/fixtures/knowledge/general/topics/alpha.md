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
- id: dispatch-weeks
  kind: figure
  title: Dispatch of AC
  shows: the hourly balance of the AC bus carrier
  recipe: dispatch-weeks
- id: not-a-recipe
  kind: figure
  title: No recipe
  shows: a slug with no recipe
  recipe: not-a-recipe
---

## Concept

Onshore wind expansion is set by land eligibility, resource quality and cost.
