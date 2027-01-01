# Maps

Two surfaces draw a map: the network tab's Map section and the project's map documents. They share
one look, one hover card style and one basemap pick. Grid and geometry layers draw the same way as
the grid and geometry charts: see [charts.md](charts.md).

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

"Open as map" on the preview's toolbar creates a map document named after the network, with the
network as its only layer, carrying the preview's encoding and committed clock, and opens it. Only
project editors see the button.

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

A click on an element makes its layer the active one. Lasso, Search buses and clearing the
selection act on the active layer only. A map has one selection: switching the active layer clears the
previous layer's picks.

## The map clock

A map has one clock. Every time-varying layer follows it, so a network, a run's results and any
other layer with time stay on the same moment.

The time strip docks under the map and picks one point on the clock's axis at a time: a step, a
slider, a play button and a readout. The steps are the resolutions the axis supports (All, Month,
Week, Day, Snapshot); Play steps through them. The slider spaces the steps evenly, so a short month
takes as much room as a long one. Holding an arrow key moves the map at once and saves the time when
the key is released or shortly after the last step. The axis is the merged timestamps of all visible
time-varying layers, so hiding a layer takes it out of the axis. The strip only shows while a
visible layer varies in time.

A map document saves its clock when you set it, as it saves the camera; the tab's `t` overrides the
saved clock while it is set.

A layer with no data at the clock's time draws its nearest snapshot instead. Its row in the Layers
pane is muted, with a mark whose tooltip says "No data at <time>, showing <nearest>", and the inspector and
legend card say "showing <nearest>" while that layer is selected.

## Map documents

A project's maps are stored documents: each has a name, is shared with everyone in the project and
is listed under **Maps** in the Explorer view (open it from the rail). Opening one opens it in a Map tab; the tab title carries
the map's name.

**Create map** in the Explorer's **Add** menu creates "Untitled map" and opens it with the name ready to edit
(Enter or leaving the field saves, Escape cancels). Names may repeat. A map's row menu has
Rename, Duplicate (named "<name> copy") and Delete, which asks first. With no maps the section
shows "No maps yet · Create map". An empty map shows an **Add a layer** button in its centre.

A map is a stack of layers over the basemap. Only project editors can create, change or delete
maps; viewers can open and look at them.

Every save of a map adds a version with its author, whether the assistant wrote it and the chat it
came from. A save made from a version that is no longer the newest is refused and the tab shows the
newer map. A run of autosaves by one person keeps about one version per ten minutes, plus the last;
saves made through the API, restores and the assistant's saves are always kept. An address or a
Restore naming an autosave dropped this way is refused with the newest version's number. Restore
copies an old version on top as a new one. Renaming a map adds no version.

The map tab's inspector has a **History** section with the author, the origin and the versions,
newest first. **Restore** sends any pending edit first, then the open map takes the restored
version. Viewers see the list without Restore. "From a chat by <name>" opens that chat at the
message when you own the chat.

### The Layers pane

While a Map tab is active, its **Layers** button opens a drawer inside the map pane, with its own
scrolling. Rows are listed top-first, each with a type icon and the layer
name. Editors also get an eye to hide or show it and, on hover, a grip to reorder and a **...** menu
with Rename, Duplicate, Mark as seen or Repair, and Remove; viewers get read-only rows. A hidden
layer is muted and loads only when shown, so a source that changed or went missing is not flagged
before that. A layer hidden after it loaded keeps its legend and stops refreshing.

The selected row is the map's active layer. Clicking a feature on the canvas picks the topmost
element and selects its layer. Hovering the map shows one block per layer under the cursor.

A row shows at most one status icon: a dot for "Source changed", a warning icon for "Source
missing", or the clock note above. The tooltip explains each. A network layer's source is its
record: a re-run or re-upload counts as a change, and a deleted network as missing.

### Adding a layer

The **+** in the Layers pane opens a searchable list of sources, grouped Networks, Run files and
Project files. Picking one adds a layer on top, selected, with the layer type inferred from the
source (a GeoTIFF or gridded NetCDF file becomes a grid, a GeoJSON file a geometry, a network a
capacity map) and opens the properties sheet. There is no type prompt; change the type later on
the sheet's Data tab, where a network can also become a network layer.

### The properties sheet

The sheet at the right of the tab shows the selected layer, in two tabs:

- **Style** has a compact legend on top, the controls of the layer type in small sections
  (a grid's band, colormap and range; a geometry's form and value; a capacity map's bus carrier,
  carriers and metric; a network layer's encoding) and the layer's opacity.
- **Data** shows the source, lets you change the layer type among those that accept the source,
  and holds the source actions below.

While the sheet is closed, one collapsible legend card for the selected layer sits on the canvas;
a network layer shows its own legend card with carrier swatches instead.
On a narrow frame the sheet overlays the map.

### Source changed and repair

A layer remembers its source's hash from the first time an editor sees it drawn. If the source file
changes afterwards the row gets a dot and the Data tab says "Source changed since this map was saved".
**Mark as seen** (there and in the row menu) moves that baseline to the current hash and clears the dot.

If the source is gone, the row is muted with a warning icon and the layer is not drawn; its
settings stay. **Repair...** (row menu and Data tab) opens the picker filtered to sources the
layer's type accepts and swaps the source in place. Nothing interrupts opening a map.

### URL state

The tab keeps its camera (`cam`) and its clock (`t`) in the URL, so a shared link opens on the same
view and moment. Layers, their order, visibility and settings are part of the stored map, not the
URL.

`t` is the clock: `all`, or a step and a point in time such as `D:2020-01-02T00:00:00.000Z`, or
`snapshot:12` for a network without timestamps. Links with an older `t` open on All.

On a network tab's Map section the fields are `carrier`, `size`, `width`, `buscolor`, `branchcolor`,
`buscmap`, `branchcmap`, `flow`, `pie`, `split`, `scale`, `hidden`, `hiddencarriers`, `geometry`,
`v` (the camera) and `t` (the clock).

## Basemap

Every map's basemap menu offers Light, Dark and None. Until you pick, the basemap follows the app
theme. The pick is stored in the browser and is one choice for both surfaces. The Light and
Dark tiles come from the deployment's configured map styles; where one is not configured the
basemap draws a plain ground.
