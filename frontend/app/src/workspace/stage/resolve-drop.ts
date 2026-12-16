import {
  MAX_PANES,
  findPane,
  findSplit,
  findTabPane,
  listPanes,
  refKey,
  type Edge,
  type Layout,
  type SurfaceRef,
} from "../layout/model"

/** What a pill carries while dragged. */
export interface DragSource extends Record<string | symbol, unknown> {
  type: "pill"
  ref: SurfaceRef
}

/** Self-describing drop targets: a pill (left/right half), the strip's tail, a pane body edge or center, a gap. */
export type DropTarget = Record<string | symbol, unknown> &
  (
    | { type: "pill"; paneId: string; index: number }
    | { type: "tail"; paneId: string }
    | { type: "center"; paneId: string }
    | { type: "edge"; paneId: string; edge: Edge }
    | { type: "gap"; splitId: string; index: number }
  )

/** The layout operation a drop stands for. */
export type DropOp =
  | { op: "move"; ref: SurfaceRef; paneId: string; index: number }
  | { op: "split"; ref: SurfaceRef; paneId: string; edge: Edge }
  | { op: "gap"; ref: SurfaceRef; splitId: string; index: number }

/**
 * Maps a drop to a layout operation, or null when nothing would change. Pure:
 * the layout supplies positions, so the index arithmetic needs no drag library.
 * `closestEdge` is the left/right half of a pill target.
 */
export function resolveDrop(
  layout: Layout,
  source: DragSource,
  target: DropTarget,
  closestEdge: string | null,
): DropOp | null {
  const { ref } = source
  const from = findTabPane(layout, ref)
  if (!from) return null
  const fromIndex = from.tabs.findIndex((t) => refKey(t.ref) === refKey(ref))
  const move = (paneId: string, index: number): DropOp | null => {
    // Same pane: the tab leaves first, so everything after it shifts left by one.
    if (paneId === from.id) {
      if (index > fromIndex) index -= 1
      if (index === fromIndex) return null
    }
    return { op: "move", ref, paneId, index }
  }
  // A new pane replaces the source pane when the dragged tab was its only one.
  const wouldExceedCap = () =>
    listPanes(layout).length + 1 - (from.tabs.length === 1 ? 1 : 0) > MAX_PANES

  switch (target.type) {
    case "pill":
      return move(target.paneId, target.index + (closestEdge === "right" ? 1 : 0))
    case "tail":
    case "center": {
      const pane = findPane(layout, target.paneId)
      return pane ? move(pane.id, pane.tabs.length) : null
    }
    case "edge":
      if (!findPane(layout, target.paneId)) return null
      if (target.paneId === from.id && from.tabs.length === 1) return null
      if (wouldExceedCap()) return null
      return { op: "split", ref, paneId: target.paneId, edge: target.edge }
    case "gap": {
      // A sole tab beside its own pane would only rebuild that pane where it already is.
      const kids = findSplit(layout, target.splitId)?.children ?? []
      const besideSelf = [kids[target.index - 1], kids[target.index]].some(
        (c) => c?.node.id === from.id,
      )
      if (from.tabs.length === 1 && besideSelf) return null
      if (wouldExceedCap()) return null
      return { op: "gap", ref, splitId: target.splitId, index: target.index }
    }
    default:
      return null
  }
}
