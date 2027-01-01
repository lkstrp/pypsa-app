---
methods:
- id: co2-budget
  role: how the emissions target enters the model and what the shipped default already
    caps — the consultant settles emissions_target against this card, never a share
- id: market-resolution
  role: the plain market run — one region per country (administrative level 0, GB
    keeps London apart), so each country clears at one price; the national benchmark
    without flow-based coupling
- id: investment-geography
  role: 'explains the siting stage, which does not run in the app — where auctioned
    capacity lands WITHOUT locational signals: eta-blended sub-market siting of fixed
    country targets (cost-optimal vs even spread, Thomassen §3.2)'
- id: flow-based-market-coupling
  role: 'explains stage 1, which does not run in the app — zonal clearing the way
    European day-ahead coupling works: zonal PTDFs on CNECs, hourly optimized GSKs
    (Thomassen §3.3), bracketed by NTC and autarky runs; a nodal/LMP design needs
    neither this nor a stage 2'
- id: redispatch
  role: explains stage 2, which does not run in the app — nodal repair of the FIXED
    zonal schedule, minimising remedial cost plus a volume penalty, cross-zonal countertrading
    capped at 30% (Thomassen §3.4). The stage-1/stage-2 wedge, redispatch volume and
    cost, is what a zonal design costs
- id: pathway-myopic
  role: the timing dimension — sequential horizons with capacity carry-over, so a
    zone map decided for 2030 is judged against the 2040 system it builds
defaults:
- aspect: nodal-lmp-duals
  is: LMPs and congestion rent fall out of any solved network's duals — bus marginal
    prices ARE locational prices at whatever resolution the network was clustered
    to
  note: 'no spec needed: nothing to change, so nothing to cite. The nodal benchmark
    of every comparison is a plain solve read through its duals'
---

## Approach

The full Thomassen two-stage pipeline — eta-blended siting, flow-based zonal clearing, priced nodal redispatch — prices the zonal wedge, but none of its three stages runs in the app: not the siting ([[investment-geography]]), not the flow-based clearing ([[flow-based-market-coupling]]), not the redispatch ([[redispatch]]). Compare a [[market-resolution]] run with the nodal one instead and call it a resolution sensitivity. The zone geometry is in reach: build_bidding_zones ships ENTSO-E/TYNDP zone shapes and clustering.administrative.level 'bz' clusters straight onto them, so current-zones vs split vs nodal is configuration, not a data project.

## Trade-offs

- one nodal solve is NOT 'the market after redispatch' — it is the efficient bound, and substituting it (Weber's shortcut) deletes exactly the inefficiency wedge being asked about; the two-stage design costs a second solve per case and is the study
- the redispatch stage must minimise volume or weighted volume, never system cost, or stage 2 silently re-derives the nodal optimum and reports that zonal pricing is free
- NTC border caps are the optimistic abstraction (no loop flows) — state the bias direction
- the zone MAP is chosen before any solving and dominates the verdict — run at least two maps unless the user brings a regulatory one; the map is where the study's compute goes

## Limitations

- the welfare split is not a wired output: per-unit producer surplus and its distributional risk-reward (Franken) and per-design consumer cost (Thomassen) are read in the literature from the solved networks of both market stages, which the app does not produce
