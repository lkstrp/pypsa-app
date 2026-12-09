/** The project's Map tab: the board's layers stacked over the shared basemap. */
import { useCallback, useEffect, useMemo, useState } from "react"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import {
  useBoard,
  useProject,
  useProjectRuns,
  useRemoveBoardEntry,
  useReorderBoard,
} from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { useIsDark } from "@/lib/theme"
import { useAuth } from "@/stores/auth"
import { useDescriptor, useScratch, useTabField } from "@/workspace"
import { EmptyMap } from "./EmptyMap"
import { LayerPanel } from "./LayerPanel"
import { MapStage } from "./MapStage"
import { POLL_MS } from "./layers/chart-query"
import { LAYER_TYPES } from "./layers/registry"
import { formatClock, parseClock, type ClockValue } from "./clock/clock"
import type { MapSelection } from "./selection/selection"
import { boardInstances, buildRows } from "./model"
import { showInTables } from "./show-in-tables"
import { useLayerMap } from "./use-layer-map"

export default function MapTab() {
  const { projectId } = useDescriptor("map")
  const isDark = useIsDark()
  const { data: project } = useProject(projectId)
  const editable = !!project && canEdit(project.effective_role)
  const [cam, setCam] = useTabField("cam")
  const [off, setOff] = useTabField("off")
  const [alpha, setAlpha] = useTabField("alpha")
  const [panel, setPanel] = useTabField("panel")
  const [t, setT] = useTabField("t")
  const [stored, setStored] = useScratch("layers")
  const [poll, setPoll] = useState(false)
  const {
    data: board,
    error,
    isPending,
    refetch,
  } = useBoard(projectId, "map", projectId, {
    throwOnError: false,
    refetchInterval: poll ? POLL_MS : false,
  })
  const { runsEnabled } = useAuth()
  const { data: runs } = useProjectRuns(projectId, {
    enabled: runsEnabled,
    throwOnError: false,
  })
  const remove = useRemoveBoardEntry(projectId, "map", projectId)
  const reorder = useReorderBoard(projectId, "map", projectId)

  const instances = useMemo(
    () => (board ? boardInstances(board, off, alpha) : []),
    [board, off, alpha],
  )
  const titles = useMemo(
    () => Object.fromEntries((board?.figures ?? []).map((f) => [f.entry_id, f.title])),
    [board],
  )
  const clockValue = useMemo(() => parseClock(t), [t])
  const onClock = useCallback((v: ClockValue) => setT(formatClock(v)), [setT])
  const selectionValue = useMemo<MapSelection>(
    () => ({ active: stored.active || null, keys: stored.keys }),
    [stored.active, stored.keys],
  )
  const onSelection = useCallback(
    (next: MapSelection) => setStored({ active: next.active ?? "", keys: next.keys }),
    [setStored],
  )
  const map = useLayerMap({
    registry: LAYER_TYPES,
    instances,
    ctx: { projectId, version: board?.version },
    clock: { value: clockValue, onValue: onClock },
    selection: { value: selectionValue, onValue: onSelection },
    isDark,
    titles,
  })
  const rows = useMemo(
    () => (board ? buildRows(board, map.layers, map.notes) : []),
    [board, map.layers, map.notes],
  )

  const busy = Object.values(map.states).some(
    (s) => s.kind === "state" && (s.code === "filling" || s.code === "live"),
  )
  useEffect(() => setPoll(busy), [busy])

  if (isPending) return <Spinner className="py-16" />
  if (!board) {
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

  return (
    <MapStage
      map={map}
      rows={rows}
      viewport={cam}
      onViewport={setCam}
      onShowInTables={(id, component, row) => {
        const path = instances.find((i) => i.id === id)?.source.path
        if (path) showInTables(projectId, path, component, row)
      }}
      panel={panel}
      onPanel={setPanel}
      empty={<EmptyMap projectId={projectId} runId={runs?.data[0]?.id} />}
      renderPanel={(close) => (
        <LayerPanel
          rows={rows}
          editable={editable}
          onToggle={(id) => setOff(off.includes(id) ? off.filter((o) => o !== id) : [...off, id])}
          onOpacity={(id, v) => setAlpha({ ...alpha, [id]: v })}
          onRemove={(id) => remove.mutate(id)}
          onReorder={(topFirst) => reorder.mutate({ entry_ids: [...topFirst].reverse() })}
          onClose={close}
        />
      )}
    />
  )
}
