/**
 * Applies the assistant's layout parts to the stage: once per turn, only the
 * final one, behind the in-use guard, and never one this browser has applied.
 */
import type { LayoutPart } from "@/lib/api/types"
import { isRecord } from "@/lib/persisted"
import { readJson, writeJson } from "@/lib/storage"
import { replayAdds, reconcile, type Adds } from "../layout/assistant"
import { refKey, type Layout, type SurfaceRef } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { isInUse } from "../stage/in-use"
import { clearPending, getPending, setPending, usePendingStore, type PendingEntry } from "./pending"
import { useAssistantPrefs } from "./prefs"
import { fromWireLayout, fromWireSurface } from "./wire"

/** Session id to the keys of the parts handled there; `[]` means seen with none. */
export const LAYOUT_APPLIED_KEY = "pypsa-assistant-layout"
/** Handled keys kept per session, newest last. */
const KEYS_PER_SESSION = 50
/** How often a held layout is checked against the user's interaction. */
const RECHECK_MS = 500

const isRecordOfKeys = (v: unknown): v is Record<string, string[]> =>
  isRecord(v) &&
  Object.values(v).every((keys) => Array.isArray(keys) && keys.every((k) => typeof k === "string"))

const readRecord = (): Record<string, string[]> =>
  readJson(LAYOUT_APPLIED_KEY, isRecordOfKeys) ?? {}

/** Marks the session seen and, given one, the key handled. */
function record(sessionId: string, key: string | null) {
  const all = readRecord()
  const keys = all[sessionId] ?? []
  const next = key && !keys.includes(key) ? [...keys, key].slice(-KEYS_PER_SESSION) : keys
  writeJson(LAYOUT_APPLIED_KEY, { ...all, [sessionId]: next })
}

const handled = (sessionId: string, key: string) => !!readRecord()[sessionId]?.includes(key)

/** A view transition for the change, unless the browser has none or the user wants less motion. */
function animated(change: () => void) {
  const doc = document as Document & {
    startViewTransition?: (cb: () => void) => unknown
  }
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
  if (doc.startViewTransition && !reduce) doc.startViewTransition(change)
  else change()
}

function addsOf(part: LayoutPart, projectId: string): Adds | null {
  if (!part.adds) return null
  return part.adds.flatMap((a) => {
    const surface = fromWireSurface(a.surface, projectId)
    if (!surface) return []
    const anchor = a.anchor ? fromWireSurface(a.anchor, projectId) : null
    return [{ surface, edge: a.edge, anchor }]
  })
}

type Attempt = "scheduled" | "held" | "inactive"

const timers = new Map<string, ReturnType<typeof setInterval>>()
/** The key of the latest layout each project received. */
const newest = new Map<string, string>()
/** Projects with a write waiting on its view transition. */
const writing = new Set<string>()

/** The stage after the entry, from the store's current state, or `held` when the guard holds it. */
function compute(
  projectId: string,
  entry: PendingEntry,
  ignoreInUse: boolean,
): { layout: Layout } | "held" | "inactive" {
  const state = useLayoutStore.getState()
  const slice = state.projects[projectId]
  if (state.activeProjectId !== projectId || !slice) return "inactive"
  const present = slice.history.present
  const guard = {
    inUse: ignoreInUse ? () => false : (ref: SurfaceRef) => isInUse(projectId, ref, present),
    // The tab cap closes only clean tabs, whatever the in-use override says.
    isDirty: (ref: SurfaceRef) => !!slice.dirty[refKey(ref)],
    lastPaneId: slice.lastPaneId,
  }
  const adds = addsOf(entry.part, projectId)
  const result = adds
    ? replayAdds(present, adds, guard)
    : reconcile(present, fromWireLayout(entry.part.layout, projectId), guard)
  return "layout" in result ? { layout: result.layout } : "held"
}

/** Schedules the entry's write when nothing holds it. `ignoreInUse` is the user's own Apply. */
function attempt(projectId: string, entry: PendingEntry, ignoreInUse: boolean): Attempt {
  const first = compute(projectId, entry, ignoreInUse)
  if (first === "held" || first === "inactive") return first
  // A view transition runs its change later, so decide on the stage and prefs as they are by then.
  writing.add(projectId)
  animated(() => {
    writing.delete(projectId)
    commit(projectId, entry, ignoreInUse)
  })
  return "scheduled"
}

/** Writes the entry, or keeps it pending when the stage or prefs no longer allow it. */
function commit(projectId: string, entry: PendingEntry, ignoreInUse: boolean) {
  // A newer turn's layout arrived while this write waited, and replaces it.
  const latest = newest.get(projectId)
  if (latest !== undefined && latest !== entry.key) {
    record(entry.sessionId, entry.key)
    return
  }
  const paused = !ignoreInUse && !useAssistantPrefs.getState().arrange
  const now = paused ? "held" : compute(projectId, entry, ignoreInUse)
  if (typeof now === "object") {
    useLayoutStore.getState().applyAssistant(now.layout)
    record(entry.sessionId, entry.key)
    if (getPending(projectId)?.key === entry.key) {
      clearPending(projectId)
      stopWatching(projectId)
    }
    return
  }
  setPending(projectId, entry)
  watch(projectId)
}

function stopWatching(projectId: string) {
  const timer = timers.get(projectId)
  if (timer !== undefined) clearInterval(timer)
  timers.delete(projectId)
}

/** Re-checks a held layout, so it applies by itself once its surfaces are idle. */
function watch(projectId: string) {
  if (timers.has(projectId)) return
  timers.set(
    projectId,
    setInterval(() => {
      const entry = getPending(projectId)
      // Paused arranging leaves the layout held, for the chip's Apply only.
      const due = entry && useAssistantPrefs.getState().arrange && !writing.has(projectId)
      if (due) attempt(projectId, entry, false)
      if (!getPending(projectId)) stopWatching(projectId)
    }, RECHECK_MS),
  )
}

/** Drops the held layout a newer one replaces, marked handled so no version switch revives it. */
function supersede(projectId: string) {
  const older = getPending(projectId)
  if (older) record(older.sessionId, older.key)
  clearPending(projectId)
  stopWatching(projectId)
}

function receive(projectId: string, entry: PendingEntry) {
  newest.set(projectId, entry.key)
  if (!useAssistantPrefs.getState().arrange) {
    // Paused, the newer turn is only marked seen, and an older held layout goes with it.
    record(entry.sessionId, entry.key)
    supersede(projectId)
    return
  }
  if (attempt(projectId, entry, false) === "scheduled") {
    // The newer layout supersedes an older held one, written or not.
    if (getPending(projectId)?.key !== entry.key) supersede(projectId)
    return
  }
  // Held, or the project is not on screen yet, so wait, replacing any older one.
  setPending(projectId, entry)
  watch(projectId)
}

/** A turn's final layout part, as its message settles. */
export function receiveLayout(projectId: string, sessionId: string, part: LayoutPart, key: string) {
  // Every handled key, so a version switch cannot bring back an older version's layout.
  if (handled(sessionId, key)) return
  receive(projectId, { key, sessionId, part })
}

/** A turn that ended without completing has its layout part marked seen, never applied. */
export function skipLayout(sessionId: string, key: string) {
  record(sessionId, key)
}

/**
 * The newest part of a snapshot. A session never watched here is only marked
 * seen, so opening an old conversation leaves the stage alone.
 */
function receiveSnapshot(
  projectId: string,
  sessionId: string,
  newest: { part: LayoutPart; key: string; complete: boolean } | null,
) {
  if (readRecord()[sessionId] === undefined) {
    record(sessionId, newest?.key ?? null)
    return
  }
  if (!newest) return
  if (newest.complete) receiveLayout(projectId, sessionId, newest.part, newest.key)
  else skipLayout(sessionId, newest.key)
}

/** The `useSessionView` options that feed one session's stream into the controller. */
export function layoutCallbacks(projectId: string, sessionId: string) {
  return {
    onLayout: (part: LayoutPart, key: string) => receiveLayout(projectId, sessionId, part, key),
    onLayoutSkipped: (key: string) => skipLayout(sessionId, key),
    onLayoutSnapshot: (newest: { part: LayoutPart; key: string; complete: boolean } | null) =>
      receiveSnapshot(projectId, sessionId, newest),
  }
}

/** Applies the held layout for the chip, whether or not its surfaces are in use. */
export function applyPending(projectId: string) {
  const entry = getPending(projectId)
  if (entry && !writing.has(projectId)) attempt(projectId, entry, true)
}

/** Drops the held layout for the chip, so it is not offered again. */
export function dismissPending(projectId: string) {
  const entry = getPending(projectId)
  if (!entry) return
  record(entry.sessionId, entry.key)
  clearPending(projectId)
  stopWatching(projectId)
}

/** Drops all held layouts and timers, for tests. */
export function resetController() {
  for (const id of [...timers.keys()]) stopWatching(id)
  newest.clear()
  writing.clear()
  usePendingStore.setState({ entries: {} })
}
