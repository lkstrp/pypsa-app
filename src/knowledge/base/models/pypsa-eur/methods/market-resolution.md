---
execution:
- kind: config
  key: clustering.mode
  value: administrative
  note: 'Tested on nwe-power-50 (2026-12-08), with the next entry and nothing else:
    36 jobs, 12 AC buses, system cost 39.5 bn EUR/a against the nodal 40.8. Clusters
    the network by administrative regions instead of k-means; read in scripts/cluster_network.py
    (mode == "administrative").'
- kind: config
  key: clustering.administrative.level
  value: 0
  note: level 0 is the country (NUTS0); 1 would be NUTS1 regions. A per-country dict
    under clustering.administrative.countries can give single countries another level.
    The default is empty. If the reference sets entries there, set each one to 0, since
    nested config merges and an empty dict leaves them in place.
- kind: invocation
  note: 'no target changes. clustering.cluster_network.n_clusters stays an integer and
    is ignored in this mode. A country can still hold an AC and a DC bus where HVDC
    ends inside it, and GB keeps two AC buses: London (NUTS1 GBI) stays a region of
    its own in every administrative mode but bz (scripts/base_network.py, "due to
    converging issues"; no config key undoes it). The network is rebuilt from clustering on, so the
    build takes about as long as the reference''s (nwe-power-50: 36 jobs, 12 AC buses).'
invalidates:
- cluster_network
- compose_network
- solve_network
budget:
  jobs: 20
  class: hours
success_metric:
- name: one-ac-bus-per-country
  needs: prepared
  check: '(lambda s: s.drop(''GB'', errors=''ignore'').max() == 1 and s.get(''GB'',
    2) == 2)(n.buses[n.buses.carrier == ''AC''].groupby(''country'').size())'
  expect: every country has one AC bus, GB two (London and the rest of Great Britain)
---

## What

A market run here is the same model at national resolution, an approximation of the zonal day-ahead market with one region per country. GB is the exception and keeps two regions, London and the rest of Great Britain. Lines inside a country disappear, so internal congestion no longer splits prices (except on the London boundary); the cross-border lines and links stay with their aggregated capacities. Switch `clustering.mode` to `administrative` with `clustering.administrative.level: 0`; everything else stays as the reference. Show the change with the regions map of the prepared network and the number of buses against the reference's.

## Notes

Bidding zones that are not countries (the Nordic and Italian zones, DK1 and DK2) are not built here: level 0 is national. A market run compares with the reference on national prices, imports and generation by country; internal grid costs and redispatch are not in it (see [[redispatch]]). A comparison between a market run and a nodal one mixes the resolution change with whatever else was changed: keep the resolution the same across the cases of a cost-benefit comparison.
