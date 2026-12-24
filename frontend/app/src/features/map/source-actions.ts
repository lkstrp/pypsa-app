/** The source-state actions of a layer, shared by the Layers pane's row menu and the properties sheet. */
import type { LayerState } from "./layers/contract"
import { useContext } from "react"
import { useMapDoc } from "./doc"
import type { LayerRowModel } from "./model"
import { markSeen } from "./spec"
import { PickerHostContext, useMapUi } from "./ui"

export interface SourceActions {
  /** Present while the source changed and can be read. */
  onMarkSeen?(): void
  /** Present while the source is missing. */
  onRepair?(): void
}

export function useSourceActions(projectId: string, mapId: string) {
  const { update } = useMapDoc(projectId, mapId)
  const { openPicker } = useMapUi(mapId)
  const host = useContext(PickerHostContext)
  return (row: LayerRowModel, state: LayerState<unknown> | undefined): SourceActions => ({
    onMarkSeen:
      row.status === "changed" && state?.kind === "ready" && state.hash
        ? () => update((s) => markSeen(s, row.id, state.hash))
        : undefined,
    // A missing join file is not the layer's source, so repairing must not swap it.
    onRepair:
      row.status === "missing" &&
      (state?.kind !== "missing" || state.path === row.instance.source.path)
        ? () => openPicker({ mode: "repair", layerId: row.id, host })
        : undefined,
  })
}
