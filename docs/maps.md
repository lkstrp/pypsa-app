# Maps

Three surfaces draw a map: the network tab's Map section, the project's Map tab and the "Open on
map" dialog. They share one look, one hover card style and one basemap pick. The figures that go on the map are
charts: see [charts.md](charts.md).

## The network's Map section

The Map section of a network tab is a preview of the network as a map layer: its buses and branches
on the basemap, with the toolbar, pill, time strip and inspector described below. The preview holds
that one network layer and has no layers panel.

The toolbar above the map picks the carrier and sets the encoding. Size and Width are chips on the
toolbar next to a flow arrows toggle; **More** opens the rest, grouped as Buses, Branches and
Display. See [Network layers](#network-layers).

The pill at the bottom centre holds the tools:

- **Pan** and **Lasso select** switch the drag mode. Lasso picks the buses it encloses.
- **Search buses** finds a bus by name and flies to it, selecting it.
- **Layers** toggles each branch layer (component and carrier), the real line paths where the
  network has line geometry, and the basemap.
- **Fit to network** frames the whole network.

The time strip docks under the map; see [The map clock](#the-map-clock).

The carrier, encoding, time, camera and hidden layers live in the tab's URL, so a copied link
restores the view. The picked buses and branch do not.

### Open as map

Saved maps, where a network opens as the only layer of its own map, are not available yet. The
preview's "Open as map" button arrives with them.

## Network layers

A network layer draws one network's buses and branches. Each network layer on a map has its own
encoding, so two networks on one map can be coloured and sized differently.

The encoding sits in two places on the toolbar. The carrier picker, the Size and Width chips and
the flow arrows toggle are always visible; **More** opens a popover with everything, in three
groups:

- **Buses**: per-carrier pies, the +/- split, bus size and bus colour with its colormap.
- **Branches**: branch width, branch colour with its colormap and flow arrows.
- **Display**: the glyph scale.

The legend card lists the carriers as swatches. Clicking a swatch hides or shows that carrier; below
them come the references for the size and the colour scales.

Hovering a bus shows its per-carrier breakdown; hovering an edge shows its endpoints and value. On
a map with several layers, hover shows one block per layer.

Clicking a bus or branch opens the inspector at the right: one bus, one branch, or the list of a
multi-bus selection, with a "Show in tables" jump. The inspector names the layer the element
belongs to. Escape or the close button clears the selection.

On a map that holds network layers, a click on an element makes its layer the active one. Lasso, Search buses and clearing the selection
act on the active layer only. A map has one selection: switching the active layer clears the
previous layer's picks.

## The map clock

A map has one clock. Every time-varying layer follows it, so a network, a run's results and any
other layer with time stay on the same moment.

The time strip docks under the map and picks one point on the clock's axis at a time: a step, a
slider, a play button and a readout. The steps are the resolutions the axis supports (All, Month,
Week, Day, Snapshot); Play steps through them. The axis is the merged timestamps of all visible
time-varying layers, so hiding a layer takes it out of the axis. The strip only shows while a
visible layer varies in time.

A layer with no data at the clock's time draws its nearest snapshot instead. Its row in the layers
panel is dimmed, with the tooltip "No data at <time>, showing <nearest>", and the inspector and
legend card say "showing <nearest>" while that layer is selected.

## The project Map tab

The Map tab stacks input layers, grids and geometries, over the basemap. It starts empty.

### Add to map

"Add to map" sits on the pill of a grid, geometry or capacity-map figure in a chat message, on a run's Inputs
board and on a report chart. It places the figure on the project's map; pressed again it takes the
figure off. The first add opens the Map tab in the background. Only project editors can add or
remove layers; for viewers the button is disabled.

### The layer panel

The panel lists the layers top-first. Each row has:

- an eye to hide or show the layer;
- the title over the figure's file name, which collapses the row;
- an opacity slider;
- the legend, or a state line while the file is not ready yet (the tab polls until it is);
- where the figure came from.

Editors also get a grip to reorder (drag, or the arrow keys on the focused grip) and a remove
button. The pill's **Fit** frames the layers, and its Layers button reopens the panel once closed.

Hovering the map shows one block per layer under the cursor, each headed by its title and file.

On a narrow frame the panel is a sheet instead: it starts closed and opens from the pill's Layers
button.

### URL state

The tab keeps its state in the URL, so shared links stay valid:

| Field | Holds |
| --- | --- |
| `cam` | the camera |
| `off` | the hidden layers |
| `alpha` | per-layer opacity |
| `panel` | whether the panel is open |

On a network tab's Map section the fields are `carrier`, `size`, `width`, `buscolor`, `branchcolor`,
`buscmap`, `branchcmap`, `flow`, `pie`, `split`, `scale`, `hidden`, `hiddencarriers`, `geometry`,
`v` (the camera) and `t` (the clock).

`t` is the clock: `all`, or a step and a point in time such as `D:2020-01-02T00:00:00.000Z`, or
`snapshot:12` for a network without timestamps. Links with an older `t` open on All.

## Open on map

"Open on map" on a figure's pill opens a full-size dialog with that one figure over the basemap. It
uses the same palette, hover and panel as the Map tab, but its single layer row is read-only: an
opacity slider and the legend, with no eye, reorder or remove. Its state is not saved and nothing
is added to the project's map.

## Basemap

Every map's basemap menu offers Light, Dark and None. Until you pick, the basemap follows the app
theme. The pick is stored in the browser and is one choice for all three surfaces. The Light and
Dark tiles come from the deployment's configured map styles; where one is not configured the
basemap draws a plain ground.
