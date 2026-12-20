/**
 * Pure rules for an assistant-made layout: replay a turn's adds onto the present
 * stage under the pinned, dirty and tab-cap guardrails. No store access.
 * The agent only fills the main and side groups; it makes a group only on an empty stage.
 */
import * as M from "./model"

/** Past this many tabs in a group the oldest assistant tabs are closed. */
export const GROUP_TAB_CAP = 5

export type Adds = {
  surface: M.SurfaceRef
  slot: "main" | "side"
  anchor: M.SurfaceRef | null
}[]
export type Guard = {
  /** A surface with unsaved edits: never closed by the tab cap. */
  isDirty: (ref: M.SurfaceRef) => boolean
}

/**
 * Replays the turn's adds. `focusGroupId` is the group of the last add in the
 * returned layout, read from that layout because ids are positional.
 */
export function applyAdds(
  present: M.Layout,
  adds: Adds,
  guard: Guard,
): { layout: M.Layout; focusGroupId: string | null } {
  let out = present
  let last: M.SurfaceRef | null = null
  for (const add of adds) {
    last = add.surface
    // A surface on the stage is activated in place, pinned or not.
    if (M.findTabGroup(out, add.surface)) {
      out = M.activate(out, add.surface)
      continue
    }
    const target =
      (add.anchor && M.findTabGroup(out, add.anchor)) ||
      (add.slot === "side" ? M.sideGroup(out) : undefined) ||
      M.mainGroup(out)
    out = M.open(out, add.surface, target?.id, { byAssistant: true })
  }
  out = trimAssistantTabs(out, guard.isDirty)
  const focus = last ? M.findTabGroup(out, last) : undefined
  return { layout: out, focusGroupId: focus?.id ?? null }
}

export function trimAssistantTabs(
  layout: M.Layout,
  isDirty: (ref: M.SurfaceRef) => boolean,
): M.Layout {
  let out = layout
  for (let i = 0; i < layout.groups.length; i++) {
    for (;;) {
      const g = out.groups[i]
      if (!g || g.tabs.length <= GROUP_TAB_CAP) break
      const victim = g.tabs.find(
        (t, j) => t.byAssistant && !t.pinned && j !== g.active && !isDirty(t.ref),
      )
      if (!victim) break
      const next = M.close(out, victim.ref)
      // The victim is never the last tab, so the close cannot empty a group.
      out = next
    }
  }
  return out
}
