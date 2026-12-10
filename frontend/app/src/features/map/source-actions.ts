/** The source-state actions of a layer, shared by the Layers pane's row menu and the properties sheet. */
import type { LayerState } from "./layers/contract"
import { useMapDoc } from "./doc"
import type { LayerRowModel } from "./model"
import { markSeen } from "./spec"
import { useMapUi } from "./ui"

export interface SourceActions {
  /** Present while the source changed and can be read. */
  onMarkSeen?(): void
  /** Present while the source is missing. */
  onRepair?(): void
}

export function useSourceActions(mapId: string) {
  const { update } = useMapDoc(mapId)
  const { openPicker } = useMapUi(mapId)
  return (row: LayerRowModel, state: LayerState<unknown> | undefined): SourceActions => ({
    onMarkSeen:
      row.status === "changed" && state?.kind === "ready"
        ? () => update((s) => markSeen(s, row.id, state.hash))
        : undefined,
    onRepair:
      row.status === "missing" ? () => openPicker({ mode: "repair", layerId: row.id }) : undefined,
  })
}
