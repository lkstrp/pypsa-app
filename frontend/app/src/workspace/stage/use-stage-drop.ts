import { useEffect, useState } from "react"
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
function stageDropOp(
  { source, location }: Pick<ElementDropTargetEventBasePayload, "source" | "location">,
  layout: Layout | undefined = presentLayout(),
): DropOp | null {
  const target = location.current.dropTargets[0]
  if (!target || !isDragSource(source.data) || !layout) return null
  return resolveDrop(
    layout,
    source.data,
    target.data as DropTarget,
    useLayoutStore.getState().frame.maxGroups,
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
          if (op.op === "move") store.move(op.ref, op.groupId, op.index)
          else if (op.op === "newGroup") store.newGroup(op.ref, op.side, null, op.desc)
          else if (isDragSource(data) && data.type === ENTRY_DRAG)
            store.open(data.desc, { groupId: op.groupId ?? undefined, index: op.index })
        },
      }),
    [],
  )
}

/** The surface being dragged, or null outside a drag. */
export function useDragSource(): DragSource | null {
  const [source, setSource] = useState<DragSource | null>(null)
  useEffect(
    () =>
      monitorForElements({
        canMonitor: ({ source }) => isDragSource(source.data),
        onDragStart: ({ source }) => isDragSource(source.data) && setSource(source.data),
        onDrop: () => setSource(null),
      }),
    [],
  )
  return source
}
