/** A map document's tab: its layers stacked, bottom-first, over the shared basemap. */
import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react"
import { sameViewport, type Bounds, type Viewport } from "@/components/map"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { isNotFound } from "@/lib/api/errors"
import { useDocument } from "@/lib/api/queries"
import { PaneSkeleton, useDescriptor, useTabEntry, useTabField } from "@/workspace"
import { useMapDoc } from "./doc"
import { AddLayerPicker } from "./AddLayerPicker"
import { EmptyMap } from "./EmptyMap"
import { LayersDrawer } from "./LayersDrawer"
import { LayerSheet } from "./LayerSheet"
import { LegendCard } from "./LegendCard"
import { MapStage } from "./MapStage"
import { showInTables } from "./show-in-tables"
import {
  expandLegend,
  useHasLayersView,
  useIsPickerHost,
  PickerHostContext,
  useMapUi,
  useRegisterTabHost,
} from "./ui"
import { useMapLayers } from "./use-map-layers"

export default function MapTab() {
  const { projectId, mapId } = useDescriptor("map")
  const { error, isPending, refetch } = useDocument(projectId, mapId, {
    throwOnError: isNotFound,
  })
  const { spec, editable, update } = useMapDoc(projectId, mapId)
  const { openPicker, sheet, drawer, legend, setSheet, setDrawer, setLegend } = useMapUi(mapId)
  const hasLayersView = useHasLayersView(mapId)
  const { groupId } = useTabEntry()
  useRegisterTabHost(mapId, groupId)
  const hostsPicker = useIsPickerHost(mapId, groupId)
  const addButton = useRef<HTMLButtonElement>(null)
  const [cam, setCam] = useTabField("cam")
  // The engine's first report is its own fit, never a user move.
  const reported = useRef(false)

  // Measured, since the strip's controls wrap in a narrow pane.
  const [stripHeight, setStripHeight] = useState(0)
  const stripRef = useCallback((strip: HTMLDivElement) => {
    const measure = () => setStripHeight(strip.offsetHeight)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(strip)
    return () => {
      observer.disconnect()
      setStripHeight(0)
    }
  }, [])

  const [viewBounds, setViewBounds] = useState<Bounds | null>(null)
  const { map, rows, states } = useMapLayers(
    spec,
    projectId,
    editable ? update : undefined,
    viewBounds,
  )
  const selected = map.selection.selection.active
  const selectedRow = rows.find((r) => r.id === selected)
  // A newly selected layer (a canvas pick or a row click) shows its legend card expanded.
  useEffect(() => {
    if (selected) expandLegend(mapId)
  }, [selected, mapId])

  if (!spec) {
    if (isPending) return <PaneSkeleton />
    return (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>The map could not be loaded</EmptyTitle>
          <EmptyDescription>{error?.message}</EmptyDescription>
        </EmptyHeader>
        <Button type="button" variant="outline" onClick={() => void refetch()}>
          Retry
        </Button>
      </Empty>
    )
  }

  const given = cam ?? spec.camera ?? null
  const onViewport = (view: Viewport, bounds: Bounds | null) => {
    setCam(view)
    setViewBounds(bounds)
    const first = !reported.current
    reported.current = true
    // A report equal to the viewport we passed is the engine landing on it, not a user move.
    if (
      editable &&
      !first &&
      !sameViewport(view, given) &&
      !sameViewport(view, spec.camera ?? null)
    )
      update((s) => ({
        ...s,
        camera: { center: [view.center[0], view.center[1]], zoom: view.zoom },
      }))
  }

  const sheetOpen = sheet && !!selectedRow
  // A type with its own Legend (the network) draws it on the stage instead of this card.
  const legendCard =
    selectedRow?.legend && !sheetOpen && !map.activeType?.Legend ? (
      <LegendCard
        name={selectedRow.name}
        legend={selectedRow.legend}
        open={legend}
        onOpenChange={setLegend}
      />
    ) : undefined

  return (
    <PickerHostContext.Provider value={groupId}>
      <div
        className="@container absolute inset-0 flex"
        style={{ "--strip-height": `${stripHeight}px` } as CSSProperties}
      >
        {/* Beside the map from @3xl, narrower it floats over the map's left edge and ends above the
            bottom-centre pill, which the time strip lifts by its own height. */}
        {drawer && (
          <div
            data-slot="layers-drawer"
            className="absolute top-2 bottom-20 left-2 mb-(--strip-height) max-md:bottom-24 z-sticky flex w-72 max-w-full flex-col overflow-hidden bg-popover @3xl:static @3xl:z-auto @3xl:m-2 @3xl:mr-0 @3xl:shrink-0"
          >
            <LayersDrawer />
          </div>
        )}
        <div className="relative min-w-0 flex-1">
          <MapStage
            map={map}
            empty={rows.length === 0}
            viewport={given}
            onViewport={onViewport}
            onShowInTables={(id, component, row) => {
              const path = rows.find((r) => r.id === id)?.instance.source.path
              if (path) showInTables(projectId, path, component, row)
            }}
            onShowSheet={selectedRow && !sheetOpen ? () => setSheet(true) : undefined}
            drawer={drawer}
            onToggleDrawer={() => setDrawer(!drawer)}
            legendCard={legendCard}
            stripRef={stripRef}
            emptyState={
              <EmptyMap
                buttonRef={addButton}
                onAdd={editable ? () => openPicker({ mode: "add", host: groupId }) : undefined}
              />
            }
          />
        </div>
        {/* Beside the map from @3xl; narrower, it floats inset and ends above the bottom-centre pill.
            A split pane can be 511.5px wide, so a 512px (@lg) threshold is missed by half a pixel. */}
        {sheetOpen && (
          <div
            data-slot="layer-sheet"
            className="absolute top-2 right-2 bottom-20 mb-(--strip-height) max-md:bottom-24 z-sticky w-72 max-w-full overflow-hidden bg-popover @3xl:static @3xl:z-auto @3xl:m-2 @3xl:ml-0 @3xl:shrink-0"
          >
            <LayerSheet
              key={selectedRow.id}
              projectId={projectId}
              mapId={mapId}
              row={selectedRow}
              state={states[selectedRow.id] ?? { kind: "pending" }}
              onClose={() => setSheet(false)}
            />
          </div>
        )}
      </div>
      {/* The picker lives in the Layers drawer while open, else in the tab. */}
      {editable && !hasLayersView && hostsPicker && (
        <AddLayerPicker projectId={projectId} mapId={mapId} anchor={addButton} />
      )}
    </PickerHostContext.Provider>
  )
}
