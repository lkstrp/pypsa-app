import {
  findGroup,
  findTabGroup,
  refKey,
  type Layout,
  type Side,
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

/** Self-describing drop targets: a pill (left/right half), a group's strip tail or body, a workspace edge, the empty stage. */
export type DropTarget = Record<string | symbol, unknown> &
  (
    | { type: "pill"; groupId: string; index: number }
    | { type: "tail"; groupId: string }
    | { type: "center"; groupId: string }
    | { type: "edge"; side: Side }
    | { type: "stage" }
  )

/** The layout operation a drop stands for. */
export type DropOp =
  | { op: "move"; ref: SurfaceRef; groupId: string; index: number }
  | { op: "newGroup"; ref: SurfaceRef; side: Side; desc?: TabDescriptor }
  | { op: "open"; ref: SurfaceRef; groupId: string | null; index: number }

/**
 * Maps a drop to a layout operation, or null when nothing would change. Pure:
 * the layout supplies positions, so the index arithmetic needs no drag library.
 * `closestEdge` is the left/right half of a pill target; `max` the group cap.
 */
export function resolveDrop(
  layout: Layout,
  source: DragSource,
  target: DropTarget,
  max: number,
  closestEdge: string | null = null,
): DropOp | null {
  const { ref } = source
  const from = findTabGroup(layout, ref)
  const count = layout.groups.length
  const pillIndex = (t: { index: number }) => t.index + (closestEdge === "right" ? 1 : 0)

  if (!from) {
    if (source.type !== ENTRY_DRAG) return null
    if (count === 0 || target.type === "stage") return { op: "open", ref, groupId: null, index: 0 }
    const open = (groupId: string, index?: number): DropOp | null => {
      const g = findGroup(layout, groupId)
      return g ? { op: "open", ref, groupId, index: index ?? g.tabs.length } : null
    }
    switch (target.type) {
      case "pill":
        return open(target.groupId, pillIndex(target))
      case "tail":
      case "center":
        return open(target.groupId)
      case "edge":
        return count + 1 > max
          ? null
          : { op: "newGroup", ref, side: target.side, desc: source.desc }
      default:
        return null
    }
  }

  const fromIndex = from.tabs.findIndex((t) => refKey(t.ref) === refKey(ref))
  const move = (groupId: string, index: number): DropOp | null => {
    // Same group, the tab leaves first, so everything after it shifts left by one.
    if (groupId === from.id) {
      if (index > fromIndex) index -= 1
      if (index === fromIndex) return null
    }
    return { op: "move", ref, groupId, index }
  }

  switch (target.type) {
    case "pill":
      return findGroup(layout, target.groupId) ? move(target.groupId, pillIndex(target)) : null
    case "tail":
    case "center": {
      const g = findGroup(layout, target.groupId)
      return g ? move(g.id, g.tabs.length) : null
    }
    case "edge": {
      const sole = from.tabs.length === 1
      // A sole tab already in the outermost group on that side would only rebuild it in place.
      const outer = layout.groups[target.side === "left" ? 0 : count - 1]
      if (sole && outer?.id === from.id) return null
      if (count + 1 - (sole ? 1 : 0) > max) return null
      return { op: "newGroup", ref, side: target.side }
    }
    default:
      return null
  }
}
