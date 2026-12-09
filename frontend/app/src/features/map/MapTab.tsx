/** A map document's tab: its layers stacked, bottom-first, over the shared basemap. */
import { useMemo, useRef } from "react"
import { sameViewport, type Viewport } from "@/components/map"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useMap } from "@/lib/api/queries"
import { useDescriptor, useTabField } from "@/workspace"
import { useMapDoc } from "./doc"
import { AddLayerPicker } from "./AddLayerPicker"
import { EmptyMap } from "./EmptyMap"
import { LayerSheet } from "./LayerSheet"
import { LegendCard } from "./LegendCard"
import { MapStage } from "./MapStage"
import { useHasLayersView, useMapUi } from "./ui"
import { useMapLayers } from "./use-map-layers"

export default function MapTab() {
  const { projectId, mapId } = useDescriptor("map")
  const { error, isPending, refetch } = useMap(mapId, { throwOnError: false })
  const { spec, editable, update } = useMapDoc(mapId)
  const { openPicker, selected, sheet, legend, pick, setSheet, setLegend } = useMapUi(mapId)
  const hasLayersView = useHasLayersView(mapId)
  const addButton = useRef<HTMLButtonElement>(null)
  const [cam, setCam] = useTabField("cam")
  // The engine's first report is its own fit, never a user move.
  const reported = useRef(false)

  const { layers, groups, bounds, rows, states } = useMapLayers(
    spec,
    projectId,
    editable ? update : undefined,
  )
  const selectedRow = rows.find((r) => r.id === selected)
  const stageRows = useMemo(
    () =>
      rows.map((r) => ({
        entryId: r.id,
        title: r.name,
        file: r.instance.source.path,
      })),
    [rows],
  )

  if (!spec) {
    if (isPending) return <Spinner className="py-16" />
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
  const onViewport = (view: Viewport) => {
    setCam(view)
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
  const legendCard =
    selectedRow?.legend && !sheetOpen ? (
      <LegendCard
        name={selectedRow.name}
        legend={selectedRow.legend}
        open={legend}
        onOpenChange={setLegend}
      />
    ) : undefined

  return (
    <>
      <div className="@container absolute inset-0 flex">
        <div className="relative min-w-0 flex-1">
          <MapStage
            rows={stageRows}
            layers={layers}
            groups={groups}
            bounds={bounds}
            viewport={given}
            onViewport={onViewport}
            onPick={pick}
            onShowSheet={selectedRow && !sheetOpen ? () => setSheet(true) : undefined}
            legendCard={legendCard}
            empty={<EmptyMap buttonRef={addButton} onAdd={() => openPicker({ mode: "add" })} />}
          />
        </div>
        {/* Beside the map from @3xl; narrower, it floats inset and ends above the bottom-centre pill.
            A split pane can be 511.5px wide, so a 512px (@lg) threshold is missed by half a pixel. */}
        {sheetOpen && (
          <div
            data-slot="layer-sheet"
            className="absolute top-2 right-2 bottom-20 z-sticky w-72 max-w-full overflow-hidden bg-popover @3xl:static @3xl:z-auto @3xl:m-2 @3xl:ml-0 @3xl:shrink-0"
          >
            <LayerSheet
              key={selectedRow.id}
              mapId={mapId}
              row={selectedRow}
              state={states[selectedRow.id] ?? { kind: "pending" }}
              onClose={() => setSheet(false)}
            />
          </div>
        )}
      </div>
      {/* The Layers view hosts the picker when it is mounted; with the sidebar collapsed the tab does. */}
      {!hasLayersView && <AddLayerPicker projectId={projectId} mapId={mapId} anchor={addButton} />}
    </>
  )
}
