/**
 * Closing stage tabs with a stop when that would throw away work that exists
 * only in memory. Every in-app close on the stage goes through here, and so do
 * undo, redo and layout links, which can take tabs off the stage too.
 */
import { showDialog } from "@/lib/stores/dialogs"
import { isDirtyKey } from "../close"
import type { TabDescriptor } from "../kinds"
import { listPanes, refKey, type Layout, type SurfaceRef } from "../layout/model"
import { activeSlice, descOf, useLayoutStore } from "../layout/store"

const isDirty = (ref: SurfaceRef) => isDirtyKey(refKey(ref))

/** The dirty surfaces of the active project that `next` takes off the stage. */
function droppedDirty(next: Layout): { key: string; desc: TabDescriptor }[] {
  const s = useLayoutStore.getState()
  const slice = activeSlice(s)
  if (!slice || !s.activeProjectId) return []
  const kept = new Set(listPanes(next).flatMap((p) => p.tabs.map((t) => refKey(t.ref))))
  return listPanes(slice.history.present).flatMap((p) =>
    p.tabs.flatMap((t) => {
      const key = refKey(t.ref)
      const desc = kept.has(key) || !slice.dirty[key] ? null : descOf(t.ref, s.activeProjectId!)
      return desc ? [{ key, desc }] : []
    }),
  )
}

/** Runs `change`, which swaps the layout for `next`, now or after a discard confirm. Returns whether it ran now. */
export function replaceLayout(next: Layout, change: () => void): boolean {
  const dirty = droppedDirty(next)
  if (dirty.length === 0) {
    change()
    return true
  }
  showDialog({ kind: "discard-tab", tabs: dirty, mode: "replace", discard: change })
  return false
}

/** Undo the last layout change, asking first when it would close dirty tabs. */
export function undoLayout() {
  const history = activeSlice(useLayoutStore.getState())?.history
  const prev = history?.past.at(-1)
  if (prev) replaceLayout(prev, () => useLayoutStore.getState().undo())
}

/** Redo the next layout change, asking first when it would close dirty tabs. */
export function redoLayout() {
  const next = activeSlice(useLayoutStore.getState())?.history.future[0]
  if (next) replaceLayout(next, () => useLayoutStore.getState().redo())
}

/** A pill's surface: its ref, and its descriptor when it resolves. */
export interface PillSurface {
  ref: SurfaceRef
  desc: TabDescriptor | null
}

export function closeSurface({ ref, desc }: PillSurface) {
  if (!desc || !isDirty(ref)) {
    useLayoutStore.getState().close(ref)
    return
  }
  showDialog({
    kind: "discard-tab",
    tabs: [{ key: refKey(ref), desc }],
    mode: "close",
    discard: () => useLayoutStore.getState().close(ref),
  })
}

/** Runs `close` at once, or behind one confirm listing the dirty tabs it would take with it. */
function closeManyWithConfirm(
  taking: PillSurface[],
  mode: "closeOthers" | "closeAssistant",
  close: () => void,
) {
  const dirty = taking.filter((o) => o.desc && isDirty(o.ref))
  if (dirty.length === 0) {
    close()
    return
  }
  showDialog({
    kind: "discard-tab",
    tabs: dirty.map((o) => ({ key: refKey(o.ref), desc: o.desc! })),
    mode,
    discard: close,
  })
}

/** One confirm covers every dirty tab the close takes, pinned tabs stay. */
export function closeOtherSurfaces(keep: SurfaceRef, others: PillSurface[]) {
  closeManyWithConfirm(others, "closeOthers", () => useLayoutStore.getState().closeOthers(keep))
}

/** Closes the pane's unpinned assistant tabs in one step, with one confirm for the dirty ones. */
export function closeAssistantSurfaces(paneId: string, placed: PillSurface[]) {
  closeManyWithConfirm(placed, "closeAssistant", () =>
    useLayoutStore.getState().closeAssistantTabs(paneId),
  )
}
