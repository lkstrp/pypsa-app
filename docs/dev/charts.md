# Charts

How a chart gets from a definition to pixels. What users can ask for: [../assistant.md](../assistant.md).

## Definition

`ChartDefinition` in `schemas/charts.py` is a union discriminated on `source`, one variant per source:
`StatisticsChart`, `CompareChart`, `AttributeChart`, `DispatchChart`, `SankeyChart`, `CostTreemapChart`,
`CapacityMapChart`, `ConversionGraphChart`, `GridChart`, `GeometryChart` and `TableChart`.
`CHART_VARIANTS` lists them. Each carries its `form`, its `query`, its `FORMS` rules and either `networks`
(record-bound) or `files` (run-file-bound: grid, geometry, table). `parse_definition`
(`services/charts/definition.py`) validates a mapping and then runs the source's `check`. `ChartDefinition` is both the
request and the echoed canonical output, so the echo carries every default and a rule that validates a
definition reads values, never `model_fields_set`.

A source is a `ChartSource` (`services/charts/source.py`), a protocol with `name`, `binds` (`"records"` or
`"files"`) and `render(definition, bound)`, plus three hooks that carry the source's own words:

| Hook | Does | Reached through |
|---|---|---|
| `title` | the default title | `title_of` |
| `lint` | what the payload draws, so the agent can check it before citing it | `lint_of` |
| `check` | refuses what needs service constants and the variant cannot say | `check_definition` |

One module per source under `services/charts/sources/` (the file-bound ones under `services/charts/inputs/`)
exposes a `SOURCE`; `registry.py` lists them in `_BUILTIN` and keys `SOURCES` by name.
`render_definition` is the one render entry point.

## Payload

A source returns a `ChartPayload`: `data` plus `unit`, `notes`, `carriers` and the compare fields. `data` is a
`ChartData` union discriminated on `kind`: `table`, `sankey`, `tree`, `graph`, `geo`, `grid`, `geometry`. The
kind is the shape of the data, the form is how it is drawn, so one kind serves several forms (a `table`
draws as bar, line, heatmap and more). `dispatch` has no kind of its own: it returns a `TableData`.

Charts are typed data on the wire, never an ECharts option: no source returns a chart library's configuration, and
the frontend compiles the payload (see Compilers). Carrier colours and names resolve once in `frontend/app/src/lib/registry/carriers.ts` (the
record's `Carrier` table, then `chart-tokens.json`, then a hash), for charts and the map alike.

A `TableData` is a tidy table plus an `Encoding`: the `x`, `series`, `time` and `facet` columns, `series_specs`
(per series value: `axis` primary or secondary, `unit`, `carrier`), `reference_lines` and a `layout` of
`overlay` or `stacked`. The tables are never sorted or pivoted server side; the duration curve sorts and the
heatmap pivots on the client.

## Compilers

`frontend/app/src/features/charts/compilers/` holds one compiler per form. `compileForm` in `index.ts`
dispatches on `data.kind`, and `compileTable` picks the form's compiler within a table (the compare and
dispatch sources route through it too). `compileStyled` adds the ordering and the `style` pass, `compileChart`
adds the `echarts` patch on top; the app draws `compileChart`, the gallery checks `compileStyled`.
The theme is applied at build time from `chartTheme(isDark)`. `features/charts/` also owns `attrs.ts`, the pill, the frame
and the gallery; `components/chart/` is the generic ECharts mount and nothing more.

## Geo

ECharts draws the inline figure and the map engine (`components/map`, deck.gl over maplibre) draws the map.
Every geo kind has both: `grid`, `geometry` and `geo` each have a compiler (`compilers/grid.ts`,
`geometry.ts`, `capacity-map.ts`) and a layer type under `features/map/layers/` (`LAYER_TYPES` in
`registry.ts`). Both read their value
scale, radii and colours from `lib/chart-style/geo-style.ts`, which imports no renderer, so the figure and
the map style a payload the same way.

The server attaches a map's OpenStreetMap context in one place: `registry.render_definition` runs every
payload through `osm.with_ground`, which sets `ChartPayload.ground` (a typed `MapContext`: areas, lines,
places, the credit, and the `bbox` it was cut for) on a `geo`, `grid` or `geometry` payload. The tiles come
from the pinned `app.osm_tiles_url` build, one zoom per window scale, and are kept under
`<data dir>/cache/osm-tiles/<build>/`. A tile that cannot be fetched leaves the payload bare with a note, and
the render cache does not keep that payload; an empty or `none` setting makes no request. The suite sets
`PYPSA_APP_APP_OSM_TILES_URL=none`; `tests/support/tiles.py` serves a synthetic tile for tests and the `.ground` gallery case.

`frameMap` (`compilers/maps.ts`) picks the map from the payload: the ground when there is one (land, water and
land cover as one registered map styled through `geo.regions`, lines and towns as silent series, the credit as
a graphic), else the context features when the payload has them, else the bundled `europe_countries` basemap
(`components/map/basemaps`) when the data lies inside its extent, else an empty frame. Its colours are the
`map` block of `chart-tokens.json`. The engine's
basemap is the user's `light`, `dark` or `none` preference (`components/map/basemap.ts`).

## Style and patch

`Presentation` (`schemas/chart_style.py`) gives every variant a typed `style` block and an `echarts` patch.
`style` is validated against the variant's form; `style.lines` become reference lines on the payload on the
server (`with_style_lines`). The patch is checked by `check_patch` against `echarts_allowlist.json`: paths
outside it are refused with their path. The client merges in two steps (`present/`): `applyStyle` applies
the knobs (axis range, legend, height) to the compiled option, then `applyPatch` merges the patch, which
filters with the same allowlist but drops refusals instead of raising.

`applyPatch` matches a `series` entry by name and drops one that matches nothing, so a patch can be valid
and change nothing. Where a definition is written (`create_chart`, a figure placed on a board) the drawn
chart is therefore held against its patch: `ChartLint.series_names` lists the names a patch can match
(a table's series values, `total` without a series column; unset where the source does not say, which
skips the check), and `refuse_unmatched_patch` (`services/charts/lint.py`) refuses an entry that names
none of them. A stored definition is never refused on the way to the screen.

## Directive

A report holds a chart as a `::chart{...}` line that carries the whole definition. `schemas/directive.py`
writes it (`chart_directive`) and reads it back (`definition_from_attrs`); `features/charts/attrs.ts`
mirrors both (`chartDirective`, `definitionFromAttrs`). Nothing is stored beside the line. Both sides name the definition's attrs one by one (`source`, `form`,
`networks` or `files`, `query`, `facet`, `fold`, `marks`, `style`, `echarts`), then the frame's (`title`,
`subtitle`, `caption`, `credit`, `width`), so a new top-level definition field also needs `chart_directive`,
`definition_from_attrs`, `_FRAME_ATTRS` or `CHART_ATTRS` to learn it.

## Edit loop

Two pieces ship. `read_chart` (`agent/charts_tools.py`, `services/assistant/chart_readback.py`) reads a chart back
by reference (a chat chart, a board entry, a report chart) as its definition, frame attrs and directive.
"Adjust in chat" (`AdjustPrompt`, `adjustMessage` in `features/charts/adjust.ts`) sends the agent a message
naming the chart in one of three surface formats; the agent reads it back, changes what was asked and
re-sends the whole definition.

## Gallery

One case per `(source, form)` in `tests/backend/services/charts/gallery_cases.py` renders to a committed payload fixture
under `frontend/app/tools/chart-gallery/fixtures/`. `test_gallery.py` fails on a diff against the fixture and checks every
form of `CHART_VARIANTS` has a case. `gallery.test.ts` compiles every fixture in light and dark, SSR-renders it
and holds it to the house invariants in `tools/chart-gallery/invariants.ts`, and a typed table keeps the declared forms
and the fixtures in step. `make chart-gallery` rewrites the fixtures and renders them to SVGs under
`data/chart-gallery/`.

## Adding a form

- A new form of a source: its `FORMS` entry and `Literal` in the variant, a compiler and its branch in
  `compileTable` or `compileForm`, a gallery case and the `DECLARED` entry in `gallery.test.ts`.
- A new source: also the variant in the union and `CHART_VARIANTS`, a `SOURCE` module listed in `_BUILTIN`, and
  a data kind in `ChartData` when no existing shape fits.
- A new geo kind: also its layer type under `features/map/layers/`, listed in `LAYER_TYPES` (`registry.ts`).

## Map-engine proof

The `maps` Playwright project screenshots the engine against committed baselines: `e2e/maps/network-map.spec.ts`
and `e2e/maps/input-layer-map.spec.ts`, run with `make test-e2e-maps`. See the map scenes in
[testing.md](testing.md).
