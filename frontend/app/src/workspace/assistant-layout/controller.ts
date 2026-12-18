/**
 * Applies the assistant's layout parts to the stage: once per turn, only the
 * final one, at once, and never one this browser has applied. A layout for a
 * project that is not on screen waits and applies when the project opens.
 */
import type { LayoutPart } from "@/lib/api/types"
import { isRecord } from "@/lib/persisted"
import { readJson, writeJson } from "@/lib/storage"
import { replayAdds, reconcile, type Adds } from "../layout/assistant"
import { listPanes, refKey, type Layout, type SurfaceRef } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { fromWireLayout, fromWireSurface } from "./wire"

/** Session id to the keys of the parts handled there; `[]` means seen with none. */
export const LAYOUT_APPLIED_KEY = "pypsa-assistant-layout"
/** Handled keys kept per session, newest last. */
const KEYS_PER_SESSION = 50

const isRecordOfKeys = (v: unknown): v is Record<string, string[]> =>
  isRecord(v) &&
  Object.values(v).every((keys) => Array.isArray(keys) && keys.every((k) => typeof k === "string"))

const readRecord = (): Record<string, string[]> =>
  readJson(LAYOUT_APPLIED_KEY, isRecordOfKeys) ?? {}

/** Reports a layout that was not applied, for the feedback evidence. */
function warnDropped(key: string, reason: string) {
  console.warn(`Assistant layout ${key} was not applied: ${reason}`)
}

/** Marks the session seen and, given one, the key handled. */
function record(sessionId: string, key: string | null) {
  const all = readRecord()
  const keys = all[sessionId] ?? []
  const next = key && !keys.includes(key) ? [...keys, key].slice(-KEYS_PER_SESSION) : keys
  writeJson(LAYOUT_APPLIED_KEY, { ...all, [sessionId]: next })
}

/** Marks a session as watched by this browser, so its snapshots deliver layouts. */
export function watchSession(sessionId: string) {
  if (readRecord()[sessionId] === undefined) record(sessionId, null)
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

function addsOf(
  part: LayoutPart,
  projectId: string,
  onUnmappable?: (kind: string) => void,
): Adds | null {
  if (!part.adds) return null
  return part.adds.flatMap((a) => {
    const surface = fromWireSurface(a.surface, projectId)
    if (!surface) {
      onUnmappable?.(a.surface.kind)
      return []
    }
    const anchor = a.anchor ? fromWireSurface(a.anchor, projectId) : null
    return [{ surface, edge: a.edge, anchor }]
  })
}

type Entry = { key: string; sessionId: string; part: LayoutPart }

/** The layout waiting for each inactive project to open; at most one, and a newer one replaces it. */
const deferred = new Map<string, Entry>()
/** The key of the latest layout each project received. */
const newest = new Map<string, string>()
/** Projects with a write waiting on its view transition. */
const writing = new Set<string>()

/** The stage after the entry, from the store's current state, or `inactive` when the project is not on screen. */
function compute(
  projectId: string,
  entry: Entry,
  onUnmappable?: (kind: string) => void,
): { layout: Layout } | "inactive" {
  const state = useLayoutStore.getState()
  const slice = state.projects[projectId]
  if (state.activeProjectId !== projectId || !slice) return "inactive"
  const present = slice.history.present
  const guard = {
    isDirty: (ref: SurfaceRef) => !!slice.dirty[refKey(ref)],
    lastPaneId: slice.lastPaneId,
  }
  const adds = addsOf(entry.part, projectId, onUnmappable)
  return adds
    ? replayAdds(present, adds, guard)
    : reconcile(present, fromWireLayout(entry.part.layout, projectId, onUnmappable), guard)
}

/** Every surface the part names that maps to one: its adds, or else the tabs of its layout. */
function namedSurfaces(part: LayoutPart, projectId: string): SurfaceRef[] {
  if (part.adds) {
    return part.adds.flatMap((a) => fromWireSurface(a.surface, projectId) ?? [])
  }
  return listPanes(fromWireLayout(part.layout, projectId).layout).flatMap((p) =>
    p.tabs.map((t) => t.ref),
  )
}

/** Schedules the entry's write, or says the project is not on screen. */
function attempt(projectId: string, entry: Entry): "scheduled" | "inactive" {
  if (compute(projectId, entry) === "inactive") return "inactive"
  // A view transition runs its change later, so decide on the stage as it is by then.
  writing.add(projectId)
  animated(() => {
    writing.delete(projectId)
    commit(projectId, entry)
  })
  return "scheduled"
}

/** Writes the entry, or defers it when the project went inactive meanwhile. */
function commit(projectId: string, entry: Entry) {
  // A newer turn's layout arrived while this write waited, and replaces it.
  const latest = newest.get(projectId)
  if (latest !== undefined && latest !== entry.key) {
    warnDropped(entry.key, "replaced-pending")
    record(entry.sessionId, entry.key)
    return
  }
  const unmappable = new Set<string>()
  const now = compute(projectId, entry, (kind) => unmappable.add(kind))
  if (now === "inactive") {
    deferred.set(projectId, entry)
    return
  }
  useLayoutStore.getState().applyAssistant(now.layout)
  if (unmappable.size) warnDropped(entry.key, `unmappable-surface:${[...unmappable].join(",")}`)
  const slice = useLayoutStore.getState().projects[projectId]
  const onStage = new Set(
    slice ? listPanes(slice.history.present).flatMap((p) => p.tabs.map((t) => refKey(t.ref))) : [],
  )
  if (namedSurfaces(entry.part, projectId).some((r) => !onStage.has(refKey(r))))
    warnDropped(entry.key, "not-placed")
  record(entry.sessionId, entry.key)
  if (deferred.get(projectId)?.key === entry.key) deferred.delete(projectId)
}

/** Records an older deferred layout as handled, so no version switch revives it. */
function supersede(projectId: string) {
  const older = deferred.get(projectId)
  if (older) record(older.sessionId, older.key)
  deferred.delete(projectId)
}

function receive(projectId: string, entry: Entry) {
  newest.set(projectId, entry.key)
  if (attempt(projectId, entry) === "scheduled") {
    supersede(projectId)
    return
  }
  // Not on screen yet, so wait for the project to open, replacing any older one.
  supersede(projectId)
  deferred.set(projectId, entry)
}

// A deferred layout applies the moment its project becomes active.
useLayoutStore.subscribe((state, prev) => {
  const id = state.activeProjectId
  if (id === prev.activeProjectId || !id) return
  const entry = deferred.get(id)
  if (entry && state.projects[id] && !writing.has(id)) attempt(id, entry)
})

/** A turn's final layout part, as its message settles. */
function receiveLayout(projectId: string, sessionId: string, part: LayoutPart, key: string) {
  // Every handled key, so a version switch cannot bring back an older version's layout.
  if (handled(sessionId, key)) return
  receive(projectId, { key, sessionId, part })
}

/** A turn that ended without completing has its layout part marked seen, never applied. */
function skipLayout(sessionId: string, key: string) {
  record(sessionId, key)
}

/** The newest part of a snapshot, only marked seen when the session was never watched. */
function receiveSnapshot(
  projectId: string,
  sessionId: string,
  newest: { part: LayoutPart; key: string; complete: boolean } | null,
) {
  if (readRecord()[sessionId] === undefined) {
    record(sessionId, newest?.key ?? null)
    if (newest?.complete) warnDropped(newest.key, "unwatched-session")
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

/** Drops all deferred layouts and write state, for tests. */
export function resetController() {
  deferred.clear()
  newest.clear()
  writing.clear()
}
