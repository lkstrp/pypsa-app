import { useEffect } from "react"
import { monitorForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { extractClosestEdge } from "@atlaskit/pragmatic-drag-and-drop-hitbox/closest-edge"
import { activeSlice, useLayoutStore } from "../layout/store"
import { resolveDrop, type DragSource, type DropTarget } from "./resolve-drop"

const isPill = (data: Record<string | symbol, unknown>): data is DragSource => data.type === "pill"

/** The one monitor for pill drags: resolves the innermost target to a layout operation and dispatches it. */
export function useStageDropMonitor() {
  useEffect(
    () =>
      monitorForElements({
        canMonitor: ({ source }) => isPill(source.data),
        onDrop: ({ source, location }) => {
          const target = location.current.dropTargets[0]
          if (!target || !isPill(source.data)) return
          const store = useLayoutStore.getState()
          const layout = activeSlice(store)?.history.present
          if (!layout) return
          const op = resolveDrop(
            layout,
            source.data,
            target.data as DropTarget,
            extractClosestEdge(target.data),
          )
          if (!op) return
          if (op.op === "move") store.move(op.ref, op.paneId, op.index)
          else if (op.op === "split") store.split(op.ref, op.paneId, op.edge)
          else store.insertAtGap(op.ref, op.splitId, op.index)
        },
      }),
    [],
  )
}
