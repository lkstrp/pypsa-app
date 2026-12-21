The query is the metric and its options, nothing else shapes the content:
there is no x, y or stacked option; the one layout choice is facet. The
encoding is a deterministic rule on the frame the query returns. x is the time
column (snapshot or step) when the frame has one, else the first groupby
column, else a structural level (network, period, scenario). The series are
the next remaining dimension. A dimension holding one value is dropped and
reported in the result's `lint.notes`. The component level is summed out
unless groupby is false.

Writing the query: omit groupby for the metric's default (usually carrier) and
pass false only to keep every asset. Leave weighting unset unless the metric
is prices; any other metric refuses an explicit value. Nothing derives groupby
for you: set it deliberately, and read lint (x, series, series_count, points,
unit) after each call to confirm the chart says what you mean. A question
about sectors (heating, transport, industry) groups by bus_carrier; there is
no sector grouper, but there is a sector facet.

A frame with more than two dimensions is refused, and the refusal names what
to drop or filter: shorten groupby, filter a dimension down to one value
(carrier, bus_carrier, at_port, components), or facet on one of them.
Bus-level dimensions can only be reduced through groupby, since there is no
bus filter. Too many series is refused the same way: filter to fewer, or fold.
For a metric that cannot be summed across components and is refused because it
spans several of them, filter components down to one or set groupby to false.
The word component is not a valid groupby value, so never add it there.

Facet splits the chart into small multiples, one panel per value of a
dimension, each with x and series chosen as usual. Facet by network to compare
scenarios over time and carrier, or by a groupby column; the forms table says
which forms facet. The sector facet (with bus_carrier in groupby, additive
metrics only) reads each bus carrier as its sector, sums within it, and gives
each panel its own value axis. Read the lint's panels and its note to confirm
the split.

Fold keeps the top n series by size and sums the rest into one Other series
(the x values, when the chart has no series), for a balance with more carriers
than the series cap. Additive metrics only; prices and other intensive metrics
are refused. The lint note says how many were folded; name the folded count
when you quote the chart.

Marks belong to the duration_curve form: a mean line and the share of
snapshots above or below each threshold, e.g. {"mean": true, "above": [100]}.
The frontend draws them and the backend computes nothing. Other forms refuse
marks.
