---
methods:
- id: investor-appraisal
  role: 'the headline: the site''s cash flows at the prices of the Katalog''s solved runs, with
    the verdict, the cost of steam by route and the sensitivities'
- id: price-formation
  role: what the electricity price read at the site's region is and is not — the marginal
    price of a cost-minimising dispatch, with its smoothness and its bounded tail
defaults:
- aspect: price-source
  is: the solved pathway runs of the sector-coupled config, six planning years, one
    run per weather year
  note: a new run is needed only when the user doubts a system assumption (a different
    carbon path, a different demand), never for the site's own figures.
- aspect: region
  is: the electricity node nearest to the site within its country
  note: say which node it is and how far from the site.
---

## Approach

The site's question is answered from the Katalog's solved runs, which `find_runs` lists. The prices are read at the site's region for every planning year and weather year: the electricity price per three-hour step, the gas price and the carbon price per year. The appraisal program then works on the user's figures for the site, the technology, the charges and taxes, the support and the financing. Nothing the site does feeds back into the system: 20 MW of new load is far below what moves a regional price.

## Trade-offs

- which run family: the sector-coupled pathway carries gas and an endogenous carbon price and reaches 2050; the power-only pathway is solved for more weather years but borrows its carbon path and has no gas price of its own
- which carbon price: the run's own value is consistent with its electricity prices but far above any market outlook from 2035; a market path is closer to what a company expects but is paired with electricity prices from a world with dear carbon
- one node or the country mean: the nearest node is the model's best local price; a company that buys at the zone price may prefer the mean over the nodes of its bidding zone

## Limitations

- prices are too smooth: against day-ahead prices of 2024 the runs show few spikes and no scarcity pricing, so a unit that earns from price spread is undervalued and one that never switches off is flattered
- the carbon price is the shadow price of the emissions cap, 487 and 700 EUR/t in 2035 and 2040 in the reference run; it is not a forecast
- three weather years are too few for a distribution, and each run builds its own fleet, so the spread mixes weather with a different system
- the gas price is a cost-table value, flat through each year, not a market curve
- 50 regions for 34 countries: the site's price is a regional price, not a nodal one
- network charges, levies, taxes and support are the user's inputs with German defaults of 2026; the model knows none of them
