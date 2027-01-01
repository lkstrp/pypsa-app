---
methods:
- id: co2-budget
  role: the frame the B2 CO2 benefit lives in — under the shipped default the cap
    binds, so an asset's emissions delta is ~0 by construction and its value shows
    up in B1 through the CO2 shadow price; settle emissions_target against this card
    before reading B2, and say whether the pair runs sector-coupled or power-only
- id: existing-fleet
  role: the reference grid's substrate — control which pre-built fleet the with/without
    pair sees before trusting any delta
- id: single-asset-cba
  role: 'the headline: a with and a without run against one reference, compared by
    the asset_cba program over their solved networks (check table first); B1 system-cost,
    B2 CO2 and B3 RES deltas, its own capex compared with the B1 saving'
- id: market-resolution
  role: the market view of the pair — both runs at one region per country when the
    user asks for a market run; never mix resolutions between the with and without
    cases
- id: multi-scenario
  role: the guideline's scenario dimension — repeat the with/without pair for each
    demand/CO2 variant, one run per case, compared in the app, to show the case holds
    beyond one future
- id: pathway-myopic
  role: the timing dimension — does the benefit persist across horizons as the system
    decarbonises around the asset
defaults:
- aspect: one-horizon
  is: one target year, all capacity decided at once; the pair inherits the reference's
    foresight and year (a Katalog run such as nwe-power-50 is one 2030 step)
  note: reach for a pathway method only when timing is the question — a single-horizon
    benefit does not need one.
- aspect: transmission-expansion
  is: the shipped config co-optimises line/link expansion under transmission_limit,
    so the rest of the grid adapts around the assessed asset unless the reference
    holds it fixed (nwe-power-50 does, with transmission_limit v1.0); the asset enters
    at its fixed size, not extendable
  note: a strict fixed-reference-grid reading wants expansion frozen — see the transmission-expansion-projects
    carrier card for the levers.
---

## Approach

One of pypsa-eur's strongest topics. The canonical study solves the system with and without the asset and reads B1/B2/B3 as the difference against the reference. Here the reference is one of the Katalog's solved runs (`find_runs`) or one of the project's own solved runs, and the asset is put in or taken out through its carrier's boundary ladder: a user's interconnector as a row in the manual project list plus the edit that makes it two-way, a listed TYNDP/NEP project by its row in the transmission project files. The two solved networks are then compared by the single-asset-cba method's program, which warns when they differ by more than the asset. System design under a whole demand scenario stays the capacity-expansion topic; this card prices the delta of one named intervention.

## Trade-offs

## Limitations

- splitting B1 into producer/consumer surplus per side and congestion rent is manual: read nodal prices and link duals off the solved pair yourself
- benefits are what a deterministic cost-minimising planner sees — no probabilistic adequacy (B6), flexibility (B7) or stability (B8) indicators, and no CBCA/wheeling revenue-allocation layer
- under the binding net-zero cap B2 is ~0 by construction
