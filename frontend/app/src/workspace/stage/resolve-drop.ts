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
import type { TabDescriptor } from "../kinds"

/** The drag type of a library entry, as `source.data.type`. */
export const ENTRY_DRAG = "entry"

/** What a drag carries: a pill of the stage, or a library entry that may be off the stage. */
export type DragSource = Record<string | symbol, unknown> &
  (
    | { type: "pill"; ref: SurfaceRef }
    | { type: typeof ENTRY_DRAG; ref: SurfaceRef; desc: TabDescriptor }
  )

/** Self-describing drop targets: a pill (left/right half), the strip's tail, a pane body edge or center, a gap. */
export type DropTarget = Record<string | symbol, unknown> &
  (
    | { type: "pill"; paneId: string; index: number }
    | { type: "tail"; paneId: string }
    | { type: "center"; paneId: string }
    | { type: "edge"; paneId: string; edge: Edge }
    | { type: "gap"; splitId: string; index: number }
    | { type: "stage" }
  )

/** The layout operation a drop stands for. */
export type DropOp =
  | { op: "move"; ref: SurfaceRef; paneId: string; index: number }
  | { op: "split"; ref: SurfaceRef; paneId: string; edge: Edge }
  | { op: "gap"; ref: SurfaceRef; splitId: string; index: number }
  | { op: "open"; ref: SurfaceRef; paneId: string | null; index: number }
  | { op: "openSplit"; ref: SurfaceRef; paneId: string; edge: Edge }
  | { op: "openGap"; ref: SurfaceRef; splitId: string; index: number }

/** The ops that bring a surface onto the stage, the ones `place` applies. */
export type PlaceOp = Extract<DropOp, { op: "open" | "openSplit" | "openGap" }>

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
  if (!from) {
    return source.type === ENTRY_DRAG ? resolveOpen(layout, ref, target, closestEdge) : null
  }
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

/** An entry that is not on the stage: every drop opens it, as a tab, beside a pane or in a new pane. */
function resolveOpen(
  layout: Layout,
  ref: SurfaceRef,
  target: DropTarget,
  closestEdge: string | null,
): DropOp | null {
  const count = listPanes(layout).length
  if (count === 0 || target.type === "stage") return { op: "open", ref, paneId: null, index: 0 }
  const open = (paneId: string, index: number): DropOp | null =>
    findPane(layout, paneId) ? { op: "open", ref, paneId, index } : null
  const end = (paneId: string) => open(paneId, findPane(layout, paneId)?.tabs.length ?? 0)
  switch (target.type) {
    case "pill":
      return open(target.paneId, target.index + (closestEdge === "right" ? 1 : 0))
    case "tail":
    case "center":
      return end(target.paneId)
    case "edge":
      if (!findPane(layout, target.paneId)) return null
      if (count + 1 > MAX_PANES) return end(target.paneId)
      return { op: "openSplit", ref, paneId: target.paneId, edge: target.edge }
    case "gap":
      if (count + 1 > MAX_PANES || !findSplit(layout, target.splitId)) return null
      return { op: "openGap", ref, splitId: target.splitId, index: target.index }
    default:
      return null
  }
}
