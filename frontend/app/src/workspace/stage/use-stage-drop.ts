import { useEffect } from "react"
import {
  monitorForElements,
  type ElementDropTargetEventBasePayload,
} from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { extractClosestEdge } from "@atlaskit/pragmatic-drag-and-drop-hitbox/closest-edge"
import type { Layout } from "../layout/model"
import { activeSlice, useLayoutStore } from "../layout/store"
import {
  ENTRY_DRAG,
  resolveDrop,
  type DragSource,
  type DropOp,
  type DropTarget,
} from "./resolve-drop"

/** Whether a drag is one the stage accepts: a pill or a library entry. */
export const isDragSource = (data: Record<string | symbol, unknown>): data is DragSource =>
  data.type === "pill" || data.type === ENTRY_DRAG

const presentLayout = () => activeSlice(useLayoutStore.getState())?.history.present

/** The layout operation a finished drag stands for, or null when it changes nothing. Pass the drag-start `layout` when the stage may have applied the drop already. */
export function stageDropOp(
  { source, location }: Pick<ElementDropTargetEventBasePayload, "source" | "location">,
  layout: Layout | undefined = presentLayout(),
): DropOp | null {
  const target = location.current.dropTargets[0]
  if (!target || !isDragSource(source.data) || !layout) return null
  return resolveDrop(
    layout,
    source.data,
    target.data as DropTarget,
    extractClosestEdge(target.data),
  )
}

/** The one monitor for pill and entry drags: resolves the innermost target to a layout operation and dispatches it. */
export function useStageDropMonitor() {
  useEffect(
    () =>
      monitorForElements({
        canMonitor: ({ source }) => isDragSource(source.data),
        onDrop: (event) => {
          const op = stageDropOp(event)
          if (!op) return
          const store = useLayoutStore.getState()
          const { data } = event.source
          if (op.op === "move") store.move(op.ref, op.paneId, op.index)
          else if (op.op === "split") store.split(op.ref, op.paneId, op.edge)
          else if (op.op === "gap") store.insertAtGap(op.ref, op.splitId, op.index)
          else if (isDragSource(data) && data.type === ENTRY_DRAG) store.place(data.desc, op)
        },
      }),
    [],
  )
}
