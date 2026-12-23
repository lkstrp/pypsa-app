---
id: investor-appraisal
title: investor appraisal — one site's investment at the prices of solved runs
family: appraisal
when_to_use:
- does an investment at one site pay off at modelled energy and carbon prices
- net present value, payback or return of a heat pump or electrode boiler against
  gas boilers
- a single asset that takes prices as given and does not change them
script: investor_appraisal.py
---

## Concept

One asset at one site takes energy prices, it does not move them. The solved runs
therefore supply the prices (electricity step by step at the site's region, gas and
carbon by year) and no new model run is needed; the appraisal is a calculation on top
of them with the site's own figures.

It is the investor's private view: after tax, in real money, discounted at the investor's
cost of capital, against carrying on with gas boilers only. Every price step is served
by the cheapest route allowed, the electricity network charge follows the site's yearly
energy and peak, and the plant's cost, grant, loan and depreciation enter as cash flows.

The verdict is yes when the net present value is positive and the simple payback is
within the investor's limit, and no otherwise; return on equity and debt cover are
reported beside it. Years between two model years blend the two yearly results, not the
prices. Years after the last model year repeat it for at most four years; an asset life
that runs beyond that is marked incomplete rather than extrapolated.
