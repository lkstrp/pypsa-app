# Charts

The assistant draws charts, and so can a report, a run's boards and a network's Results tab. Every
chart is one source drawn as one form. You ask for a form in chat, or write it into a report, and
the same chart can be adjusted later in words.

## Forms

Each source offers its own forms. Charts of a network are drawn from its results; charts of a run's
files are drawn from the files in its workdir (see [runs.md](runs.md#input-charts)).

### Networks

- **Statistics**: any statistic over up to eight networks, as bar, stacked bar, line, area,
  duration curve or heatmap. Time, or the first groupby column, is on x and the next dimension is
  the series; more than two dimensions are refused. A chart can be split into small multiples,
  fold the smallest series into one Other, and, on a duration curve, mark thresholds. A carrier
  without a limit, such as a store of unlimited size, is left out of a chart and named in a note.
- **Compare**: one metric across two to twelve networks, as stacked bars, a delta to the reference,
  dots, lines over time or a scorecard. The first network is the reference unless another is named.
- **Attribute**: a numeric component attribute of one network, as one bar per component, a line
  aggregated over components, or a heatmap of the top components per step.
- **Dispatch**: storage charge, discharge and state of charge, or generator output, of one carrier
  in one network. It needs a time axis.
- **Sankey**: the energy flows of one network, carriers supplying and drawing from each bus
  carrier, laid out sector by sector. A flow under the threshold (2 % by default) of its bus
  carrier's throughput pools into one "other" node per side. A pool that stays under the threshold
  itself is left out and counted in a note. A one-to-one chain (a supply and its bus, a bus and its
  only load) is drawn as one node; its hover names what it took in.
- **Cost treemap**: the system cost of one network, sectors outside and carriers inside, sized by
  cost. Small items are summed as Other; revenues under 1 % of the cost are a note, not a panel.
- **Capacity map**: the capacity of one network as a pie per bus on a map, sliced by carrier.
  Buses without valid coordinates are not drawn.
- **Conversion graph**: what converts into what in one network, bus carriers as hubs. Structure
  only, no numbers.

### Run files

- **Grid**: a variable of a NetCDF or GeoTIFF file as coloured cells on a map.
- **Geometry**: the features of a GeoJSON or CSV file on a map, as polygons coloured by a value,
  points or lines.
- **Table**: a CSV or NetCDF file as bars, stacked bars, lines, areas or a heatmap, with filters and
  an aggregate for rows that share a key.

## Where charts appear

- **Chat**: the assistant may point at one figure that carries a reply's point. The card and its copied link both open the tab on that figure, in its section, and ring it. Hovering the card marks the tab.
- **Boards**: a run's Inputs board and a network's Results tab hold charts as figures.
- **File tab**: a project file opens with the figure the model's knowledge defines for it,
  otherwise with a default figure where its structure allows one:
  - NetCDF: its first gridded variable on a map, averaged over time.
  - GeoTIFF: its first band on a map.
  - GeoJSON: polygons coloured by area, or points or lines.
  - CSV: points on a map when it has coordinate columns, otherwise its first numeric column as
    bars, over the first 50 rows.

  Any other file shows its image, its text or why it has no chart.
- **Reports**: a chart is a block of the report. The pill's Add to report menu appends a chat or
  board chart to one.

## Item tab

A chart or a table opens as a tab of its own, for example from a link
(`/projects/<id>/charts/<chart id>`, `/projects/<id>/tables/<table id>`). The tab always shows the
current version and redraws when a new one is saved. It has no Explorer entry.

One row sits above the drawing. On the left is the caption, else a summary of what is drawn, such
as "Network A, by carrier, MW". On the right are **Adjust in chat**, **Download PNG** (charts),
**Download CSV** (when there is a data table), **About** and **Add to report**. Adjust and Add to
report need the editor role. Adjusting a chart here changes it everywhere, and the box lists where
else it is used. About shows the author, the chat it came from and the versions, and
an editor can restore one. A deleted chart or table leaves a missing placeholder in its tab.

## Tables

A table is for exact values read or compared row by row. It draws a statistic over one or more
networks, or the rows of a CSV or NetCDF file, and is queried live like a chart. It shows every
column with the first one pinned and the header fixed, scrolls inside, and counts rows and columns
underneath. A network shows by its name, or by its path when two in the table share one. Past
1,000 rows it shows the first 1,000 and says so. A file with more than 100
columns is refused until the table names the ones to show.

A report cites a table with `::table{address="table:<id>"}`, which **Add to report** writes.
Adjusting a table changes it wherever its newest version is shown. A chat card and a citation with
`@<n>` after the id keep their version.

## One chart, one address

A chart is one thing with one address. A chat card, a board figure and a report that show it all
hold that address, not a copy of the chart. `chart:<id>` means the newest version, `chart:<id>@3`
means version 3 and stays as it is. A board figure that nobody has adjusted is one of the built-in
figures and is named by its place, such as `network:<path>#results/<figure>`, which always means
what that place shows now.

### In a report

A report cites a chart with one line:

```md
::chart{address="chart:<id>"}
```

The line can also carry `title`, `subtitle`, `caption`, `credit` and `width`, which change how this
report frames the chart. Without them the report shows the chart's own title and caption. Saving
the report gives the line an `id`, which names that place in the report.

You can still write a chart out in the line (`source`, `form` and the rest). Saving the report
turns it into a chart of its own and rewrites the line to cite it.

**Add to report** writes the citing line, and **Copy directive** copies it. From a chat card of an
older version they cite that version, otherwise the newest, so the report shows later changes.
Adding a chart to a report that already cites the address changes nothing.

### Keep

A chart drawn in chat is not listed among the project's charts. Any project member can open it by
its address. Adding it to a board or a report lists it, and so does **Keep** on the chat card,
which then says Kept.

Deleting a conversation also deletes the charts made in it that were never listed. Listed charts
stay. Deleting a chart itself leaves a "Missing figure" placeholder where a board or a report
showed it, which you can remove. A built-in board figure that was adjusted shows its original again.

### Change everywhere or only here

Adjusting a chart saves a new version of it, which every place showing its newest version then
draws. When such a place exists besides the one you are adjusting, the box lists where the chart is
used and offers **Change everywhere** and **Change only here**. An older pinned version of a listed
chart always offers the choice and starts at only here. Only here gives this place a copy of
its own and leaves the others as they are. Other places that pin a version never change, but a
pinned report line you adjust from moves to the new version. Another person's conversation is named
only as "Chat by <name>".

## The pill

Hovering a chart, or selecting it in a report, shows its pill. What it offers depends on the chart
and the surface:

- **Download PNG** and **Download CSV** export the figure and its data table. A sankey, treemap,
  graph or map has no table, so no CSV.
- **Fullscreen** opens the chart large.
- **Adjust in chat** opens a small box where you say what to change; the message goes to the
  assistant naming the chart. The boards show it as a button labelled Adjust.
- **Add to report** appends the chart to a report.
- On a chat card, **Copy directive** copies the line a report cites the chart with, and **Keep**
  lists the chart.
- In a report, the pill also has a width control (1/3, 1/2, 2/3 inside a row), **Edit directive**
  and **Delete**.

## What the assistant can change

Ask for a change with Adjust in chat or just in words; the assistant reads the chart back, changes
what you asked and sends the whole chart again. It can set:

- **Colours**: a colour per series, by CSS name, hex, rgb or hsl.
- **Axis range and log**: a lower and upper bound and a logarithmic scale, per axis, including the
  secondary y axis where the chart has one.
- **Order**: categories by value or by name, or the series in a stated order.
- **Legend**: at the bottom, at the right or hidden.
- **Height**: from 240 to 960 pixels.
- **Reference lines**: horizontal or vertical lines at a value, with an optional label, on the
  cartesian forms that allow them.
- **Small tweaks**: anything else the chart library exposes within a fixed allow list is merged
  over the drawn chart. A tweak outside the list, or one that names a series the chart does not
  draw, is refused by the assistant and ignored in a report.

## Maps

Grid, geometry and capacity-map layers are built in a stored map document, not placed from a chart.
Map documents, the Layers pane and the basemap pick are in [maps.md](maps.md). The inline figure
never uses map tiles: it stands on OpenStreetMap context (water, land cover, rivers, roads, rail, the
coast, borders and towns), read by the server from the vector tile build `PYPSA_APP_APP_OSM_TILES_URL` names and
credited in the map's corner. With that setting empty or `none` the figure draws on a plain land
frame and nothing is fetched.
