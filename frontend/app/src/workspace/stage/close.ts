/**
 * Closing stage tabs with a stop when that would throw away work that exists
 * only in memory. Every in-app close on the stage goes through here, and so do
 * undo, redo and layout links, which can take tabs off the stage too.
 */
import { showDialog } from "@/lib/stores/dialogs"
import type { TabDescriptor } from "../kinds"
import { listTabs, refKey, type Layout, type SurfaceRef } from "../layout/model"
import { topTurn, type TurnRef } from "../layout/history"
import { activeSlice, descOf, shownRefs, useLayoutStore } from "../layout/store"

type DirtySurface = { key: string; desc: TabDescriptor }

/** The dirty surfaces a tab shows in the active project: itself, or a half of its compare. */
function dirtyShown(refs: SurfaceRef[]): DirtySurface[] {
  const s = useLayoutStore.getState()
  const slice = activeSlice(s)
  const projectId = s.activeProjectId
  if (!slice || !projectId) return []
  const seen = new Set<string>()
  return refs.flatMap((ref) =>
    shownRefs(ref, projectId).flatMap((r) => {
      const key = refKey(r)
      if (seen.has(key) || !slice.dirty[key]) return []
      seen.add(key)
      const desc = descOf(r, projectId)
      return desc ? [{ key, desc }] : []
    }),
  )
}

/** The dirty surfaces of the active project that `next` takes off the stage. */
function droppedDirty(next: Layout): DirtySurface[] {
  const s = useLayoutStore.getState()
  const slice = activeSlice(s)
  const projectId = s.activeProjectId
  if (!slice || !projectId) return []
  const kept = new Set(listTabs(next).flatMap((t) => shownRefs(t.ref, projectId).map(refKey)))
  return dirtyShown(listTabs(slice.history.present).map((t) => t.ref)).filter(
    (d) => !kept.has(d.key),
  )
}

/** The dirty surfaces closing `refs` takes off the stage, shown by them and by no other tab. */
function closedDirty(refs: SurfaceRef[]): DirtySurface[] {
  const s = useLayoutStore.getState()
  const slice = activeSlice(s)
  const projectId = s.activeProjectId
  if (!slice || !projectId) return []
  const closing = new Set(refs.map(refKey))
  const kept = new Set(
    listTabs(slice.history.present)
      .filter((t) => !closing.has(refKey(t.ref)))
      .flatMap((t) => shownRefs(t.ref, projectId).map(refKey)),
  )
  return dirtyShown(refs).filter((d) => !kept.has(d.key))
}

/** Runs `change`, which swaps the layout for `next`, now or after a discard confirm. Returns whether it ran now. */
export function replaceLayout(next: Layout, change: () => void): boolean {
  const dirty = droppedDirty(next)
  if (dirty.length === 0) {
    change()
    return true
  }
  showDialog({
    kind: "discard-tab",
    tabs: dirty,
    mode: "replace",
    discard: change,
  })
  return false
}

let turnUndoer: ((turn: TurnRef) => Promise<void>) | null = null

/** Registers what undoes an agent turn, the backend revert and the layout inverse ops. */
export function setTurnUndoer(fn: ((turn: TurnRef) => Promise<void>) | null) {
  turnUndoer = fn
}

/** Undo the last layout change, asking first when it would close dirty tabs. A turn on top goes to the turn undoer. */
export function undoLayout() {
  const history = activeSlice(useLayoutStore.getState())?.history
  if (!history) return
  const turn = topTurn(history)
  if (turn) {
    // The undoer skips a turn whose undo is in flight, so a repeated key press posts nothing.
    if (turnUndoer) void turnUndoer(turn)
    return
  }
  const prev = history.past.at(-1)
  if (prev?.kind === "state") replaceLayout(prev.value, () => useLayoutStore.getState().undo())
}

/** Redo the next layout change, asking first when it would close dirty tabs. */
export function redoLayout() {
  const next = activeSlice(useLayoutStore.getState())?.history.future[0]
  if (next) replaceLayout(next.value, () => useLayoutStore.getState().redo())
}

/** A pill's surface: its ref, and its descriptor when it resolves. */
export interface PillSurface {
  ref: SurfaceRef
  desc: TabDescriptor | null
}

export function closeSurface({ ref, desc }: PillSurface) {
  const dirty = desc ? closedDirty([ref]) : []
  if (dirty.length === 0) {
    useLayoutStore.getState().close(ref)
    return
  }
  showDialog({
    kind: "discard-tab",
    tabs: dirty,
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
  const dirty = closedDirty(taking.filter((o) => o.desc).map((o) => o.ref))
  if (dirty.length === 0) {
    close()
    return
  }
  showDialog({
    kind: "discard-tab",
    tabs: dirty,
    mode,
    discard: close,
  })
}

/** One confirm covers every dirty tab the close takes, pinned tabs stay. */
export function closeOtherSurfaces(keep: SurfaceRef, others: PillSurface[]) {
  closeManyWithConfirm(others, "closeOthers", () => useLayoutStore.getState().closeOthers(keep))
}

/** Closes the group's unpinned assistant tabs in one step, with one confirm for the dirty ones. */
export function closeAssistantSurfaces(groupId: string, placed: PillSurface[]) {
  closeManyWithConfirm(placed, "closeAssistant", () =>
    useLayoutStore.getState().closeAssistantTabs(groupId),
  )
}
