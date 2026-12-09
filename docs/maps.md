# Maps

Two surfaces draw a map: the network tab's Map section and the project's map documents. They share
one look, one hover card style and one basemap pick. Grid and geometry layers draw the same way as
the grid and geometry charts: see [charts.md](charts.md).

## The network's Map section

The Map section of a network tab draws the network's buses and branches on the basemap. A toolbar
above the map picks the carrier and edits the encoding: size, bus and branch colour and colormaps,
per-carrier pies, a +/- split, flow arrows and the glyph scale.

The pill at the bottom centre holds the tools:

- **Pan** and **Lasso select** switch the drag mode. Lasso picks the buses it encloses.
- **Search buses** finds a bus by name and flies to it, selecting it.
- **Layers** toggles each branch layer (component and carrier), the real line paths where the
  network has line geometry, and the basemap.
- **Fit to network** frames the whole network.

Hovering a bus shows its per-carrier breakdown; hovering an edge shows its endpoints and value.
Clicking a bus or branch opens the inspector at the right: one bus, one branch, or the list of a
multi-bus selection, with a "Show in tables" jump. Escape or the close button clears the selection.

The time strip docks under the map and picks one bucket of the snapshot axis at a time. It offers
the resolutions the axis supports (All, Month, Week, Day, Snapshot) and a play button that steps
through the buckets.

The carrier, encoding, time bucket, camera and hidden layers live in the tab's URL, so a copied
link restores the view. The picked buses and branch do not.

## Map documents

A project's maps are stored documents: each has a name, is shared with everyone in the project and
is listed under **Maps** in the sidebar. Opening one opens it in a Map tab; the tab title carries
the map's name.

The **+** on the Maps header creates "Untitled map" and opens it with the name ready to edit
(Enter or leaving the field saves, Escape cancels). Names may repeat. A map's row menu has
Rename, Duplicate (named "<name> copy") and Delete, which asks first. With no maps the section
shows "No maps yet · New map". An empty map shows an **Add a layer** button in its centre.

A map is a stack of layers over the basemap. Only project editors can create, change or delete
maps; viewers can open and look at them.

### The Layers pane

While a Map tab is active, the sidebar shows a Layers pane below the explorer, with its own
scrolling and a draggable divider. Rows are listed top-first, each with a type icon and the layer
name. Editors also get an eye to hide or show it and, on hover, a grip to reorder and a **...** menu
with Rename, Duplicate, Mark as seen or Repair, and Remove; viewers get read-only rows. A hidden
layer is muted.

The selected row is the map's active layer. Clicking a feature on the canvas picks the topmost
element and selects its layer. Hovering the map shows one block per layer under the cursor.

A row shows at most one status icon: a dot for "Source changed", a warning icon for "Source
missing". The tooltip explains either.

### Adding a layer

The **+** in the Layers pane opens a searchable list of sources, grouped Networks, Run files and
Project files. Picking one adds a layer on top, selected, with the layer type inferred from the
source (a GeoTIFF or gridded NetCDF file becomes a grid, a GeoJSON file a geometry, a network a
capacity map) and opens the properties sheet. There is no type prompt; change the type later on
the sheet's Data tab.

### The properties sheet

The sheet at the right of the tab shows the selected layer, in two tabs:

- **Style** has a compact legend on top, the controls of the layer type in small sections
  (a grid's band, colormap and range; a geometry's form and value; a capacity map's bus carrier,
  carriers and metric) and the layer's opacity.
- **Data** shows the source, lets you change the layer type among those that accept the source,
  and holds the source actions below.

While the sheet is closed, one collapsible legend card for the selected layer sits on the canvas.
On a narrow frame the sheet overlays the map.

### Source changed and repair

A layer remembers a hash of its source when it is saved. If the source file changes afterwards the
row gets a dot and the Data tab says "Source changed since this map was saved". **Mark as seen**
(there and in the row menu) stores the current hash and clears the dot.

If the source is gone, the row is muted with a warning icon and the layer is not drawn; its
settings stay. **Repair...** (row menu and Data tab) opens the picker filtered to sources the
layer's type accepts and swaps the source in place. Nothing interrupts opening a map.

### URL state

The tab keeps its camera in the URL (`cam`), so a shared link opens on the same view. Layers, their order, visibility and settings are part of the stored map, not the URL.

## Basemap

Every map's basemap menu offers Light, Dark and None. Until you pick, the basemap follows the app
theme. The pick is stored in the browser and is one choice for both surfaces. The Light and
Dark tiles come from the deployment's configured map styles; where one is not configured the
basemap draws a plain ground.
