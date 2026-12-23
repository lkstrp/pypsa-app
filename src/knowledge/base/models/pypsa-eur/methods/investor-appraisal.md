## What

Reads three quantities from the solved networks of a config and appraises the site on them. The electricity price is the marginal price of the AC bus nearest to the site in its country, per snapshot with the snapshot's hours; the gas price is the mean marginal price of the gas bus at that location; the carbon price is the shadow price of the CO2Limit constraint, or the configured emission price where the run has no cap. The pathway run with the most horizons is the base; the other weather-year runs of the same config show the spread.

## Notes

The sector-coupled config supplies all three quantities. A power-only config has no gas bus: its gas price is taken from the sector-coupled run for the same horizon, and its carbon price is the configured path. Prices are in the real euros of the run's cost data. The sector-coupled config has 50 regions, so the site's price is a regional price. The steps are three hours long: a unit that reacts within the hour sees a smoother price than the market's.
