---
methods:
- id: flat
  role: compare optimal capacity between two solved networks
- id: dir
  role: how much of the onshore wind output is curtailed
defaults:
- aspect: carrier
  is: onwind
  note: the statistic is optimal_capacity
---

## Approach

The electricity workflow builds onshore wind as extendable generators per cluster, capped by land eligibility.

## Trade-offs

- coarser clustering hides siting differences inside a region

## Limitations

- land eligibility is computed once per cutout, not per scenario
