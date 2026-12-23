/** The map's layers list, top-first, with a plus button to add one. */
import { useEffect, useRef } from "react"
import { monitorForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { extractClosestEdge } from "@atlaskit/pragmatic-drag-and-drop-hitbox/closest-edge"
import { Plus } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { EmptyList, ErrorState } from "@/components/list-rows"
import { isNotFound } from "@/lib/api/errors"
import { useDocument } from "@/lib/api/queries"
import { AddLayerPicker } from "./AddLayerPicker"
import { useMapDoc } from "./doc"
import { LAYER_DRAG, LayerRow } from "./LayerRow"
import type { MapDescriptor } from "./kind"
import { duplicateLayer, moveLayers, patchLayer, removeLayer } from "./spec"
import { useSourceActions } from "./source-actions"
import { useMapUi, useRegisterLayersView } from "./ui"
import { useMapLayers } from "./use-map-layers"

export default function LayersView({ desc }: { desc: MapDescriptor }) {
  const { projectId, mapId } = desc
  const { spec, editable, update } = useMapDoc(projectId, mapId)
  const { error, refetch } = useDocument(projectId, mapId, {
    throwOnError: isNotFound,
  })
  const { openPicker, closePicker, picker } = useMapUi(mapId)

  const { map, states, rows } = useMapLayers(spec, projectId, editable ? update : undefined)
  const selected = map.selection.selection.active
  const select = map.selection.setActive
  const sourceActions = useSourceActions(projectId, mapId)
  const ids = rows.map((r) => r.id)
  const plus = useRef<HTMLButtonElement>(null)
  useRegisterLayersView(mapId)

  const place = (from: string, to: string, edge: "top" | "bottom") => {
    if (!editable || from === to) return
    const next = ids.filter((id) => id !== from)
    next.splice(next.indexOf(to) + (edge === "bottom" ? 1 : 0), 0, from)
    if (next.every((id, i) => id === ids[i])) return
    update((s) => moveLayers(s, next))
  }
  const latest = useRef(place)
  latest.current = place

  useEffect(
    () =>
      editable
        ? monitorForElements({
            canMonitor: ({ source }) => source.data.type === LAYER_DRAG,
            onDrop: ({ source, location }) => {
              const target = location.current.dropTargets[0]
              if (!target) return
              const edge = extractClosestEdge(target.data)
              if (edge !== "top" && edge !== "bottom") return
              latest.current(String(source.data.id), String(target.data.id), edge)
            },
          })
        : undefined,
    [editable],
  )

  // A repair picker on a layer that is gone (removed here or by a collaborator) goes with it; the
  // selection falls back on its own.
  useEffect(() => {
    if (spec && picker?.mode === "repair" && !ids.includes(picker.layerId)) closePicker()
  })

  return (
    <section aria-label="Layers" className="flex min-h-0 flex-1 flex-col">
      <header className="flex h-8 shrink-0 items-center justify-between pr-2 pl-5 text-panel font-medium">
        Layers
        {editable && (
          <IconButton
            ref={plus}
            label="Add layer"
            size="icon-xs"
            onClick={() => openPicker({ mode: "add" })}
          >
            <Plus className="size-3.5" />
          </IconButton>
        )}
      </header>
      {!spec && error ? (
        <ErrorState error={error} onRetry={() => void refetch()} />
      ) : (
        rows.length === 0 && <EmptyList>No layers yet</EmptyList>
      )}
      <ul className="min-h-0 flex-1 overflow-y-auto">
        {rows.map((row, i) => {
          const state = states[row.id]
          return (
            <LayerRow
              key={row.id}
              row={row}
              selected={selected === row.id}
              onSelect={() => select(row.id)}
              edit={
                editable
                  ? {
                      onToggle: () => update((s) => patchLayer(s, row.id, { visible: row.hidden })),
                      onRename: (name) => update((s) => patchLayer(s, row.id, { name })),
                      onDuplicate: () => update((s) => duplicateLayer(s, row.id)),
                      ...sourceActions(row, state),
                      onRemove: () => update((s) => removeLayer(s, row.id)),
                      onMove: (delta) => {
                        const to = ids[i + delta]
                        if (to) place(row.id, to, delta < 0 ? "top" : "bottom")
                      },
                    }
                  : undefined
              }
            />
          )
        })}
      </ul>
      <AddLayerPicker projectId={projectId} mapId={mapId} anchor={plus} />
    </section>
  )
}
