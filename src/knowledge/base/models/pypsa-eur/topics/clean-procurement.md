---
methods:
- id: co2-budget
  role: the background emissions policy the consumer buys clean power inside — the
    shipped default already caps the whole system, so a matching rule's scope-2 saving
    and premium are measured against a decarbonising grid, not a fossil one; settle
    emissions_target against this card, never as a renewable share
- id: hourly-matching
  role: 'explains the 24/7 rule and does not run in the app: Riepin''s CFE score,
    what counts per snapshot, and why coarse time steps make hourly matching look
    cheap'
- id: annual-matching
  role: 'explains the volumetric rules and does not run in the app: the 100% renewable
    PPA (one balance over the year, storage uncredited) and the monthly RFNBO regime'
- id: price-formation
  role: 'the cost to everyone else: bounded prices with a declared VOLL and the price
    duration curve of each run, with and without the consumer''s load, not per matching
    rule'
- id: multi-scenario
  role: 'the background dimension: one run per background scenario (CO2 policy or
    target year), compared in the app'
- id: single-asset-cba
  role: 'the comparison case read the guideline way: PINT the consumer alone as a
    demand op against the fixed reference — B1 is the grid-mix cost of serving the
    load, not the cost of a matching rule'
- id: existing-fleet
  role: the reference grid's substrate — control which pre-built fleet the with/without
    pair sees before trusting any delta
defaults:
- aspect: no-procurement-rule
  is: loads are fixed p_set profiles on the low-voltage buses and nothing constrains
    where their electricity comes from — a default run is the no-rule counterfactual,
    the grid-mix cost of serving the load, not a 100% renewable PPA and not a CFE
    score
  note: no config key turns a matching rule on.
---

## Approach

No matching rule runs in the app, so no premium, CFE score or procured mix per rule can be computed. What can be answered: a run with and one without the consumer's load give the cost of serving it from the grid mix. That is the comparison case a premium is measured against, not a matching result; say so. The carrier card electricity-load holds the load ("a large constant consumer at one place"): it goes to the bus nearest the place, so a site named as a city never forces a coarser spatial resolution, and it edits the workflow's files, so it needs a study that can edit them.

What follows describes the method, not something the app runs. In Riepin 2024's design ONE participating consumer (a flat load at its own bus behind the zone's AC bus) contracts a portfolio of new wind, solar, battery, H2-chain and firm assets in its zone, with an import link and a capped export link. The rule is one constraint per snapshot (hourly), per calendar month or per year, plus a 20% cap on excess sales. The cases no rule, annual, monthly and hourly by CFE score then give the premium in EUR/MWh over the grid-mix purchase, the system-cost delta, the ex-post CFE score, the procured mix and scope-2 emissions. The CFE score sweep is the emission-reduction ladder: 0.8 to 1.0 hourly, against the annual rung and no rule. Grid imports are uncredited in the linear form; Riepin's grid-CFE credit is bilinear and solved in passes. Additionality, cross-zone deliverability and gCO2/kWh certification are readings, not constraints.

## Trade-offs

- the snapshot resolution IS the strictness: ideal is 1-hourly, and 3-hourly was still used in Riepin 2024; coarser steps or segmentation make hourly matching look cheap, so a matching study pays in time steps and saves on nodes instead
- what counts is a formulation choice: under the hourly rule the method counts dispatched supply plus NET storage minus excess (Riepin Eq. 2), under the annual and monthly windows the contracted plants' AVAILABLE generation, the volume a PPA sells whether consumed, sold or curtailed — crediting gross discharge or dispatched generation under a binding excess cap makes the LP build a lossy charger/discharger loop as an energy sink
- strictness redistributes cost as much as it adds it — the price duration curve and non-participating consumers' cost belong beside any premium

## Limitations

- an annual rule that credits storage discharge is satisfiable by a battery charged on fossil power — the method leaves storage uncredited over the year, and scope-2 emissions are what show an annual rule moving emissions rather than cutting them
- crediting grid imports at the grid's hourly CFE share is bilinear — the method is linear without the credit; solving it in two passes is an assumption until the passes and the residual are reported
- additionality is a reading, not a constraint: the method's portfolio is new by construction and the no-rule case is the counterfactual, but the background system re-optimises around the consumer; Schumm 2025's build-year filter is not part of it
- deliverability is the consumer's own zone bus by construction — a portfolio spread over zones is outside the method, and nothing tracks a GO or REC through storage
- scope-2 in the method is imports x zonal hourly generation intensity, an average not a marginal, and it moves with what the rule counts; it is not a certified gCO2/kWh
