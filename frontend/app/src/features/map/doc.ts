/** The map draft in a zustand store keyed by map id, saved by a debounced whole-spec PUT. */
import { useCallback, useEffect } from "react"
import { create } from "zustand"
import type { MapResponse, MapSpec } from "@/lib/api/types"
import { useQueryClient, type QueryClient } from "@tanstack/react-query"
import { ApiError, isNotFound } from "@/lib/api/errors"
import {
  MapConflictError,
  mapKeys,
  newerToken,
  putMap,
  showApiError,
  toast,
  useMap,
  useProject,
} from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"

export const SAVE_DEBOUNCE_MS = 600
export const CONFLICT_MESSAGE = "Someone else changed this map; your last change was not saved"

interface Draft {
  name: string
  spec: MapSpec
  /** The `updated_at` of the version the draft is based on. */
  token: string
  dirty: boolean
  saving: boolean
}

export const useMapDocStore = create<{ drafts: Record<string, Draft> }>(() => ({
  drafts: {},
}))

const setDraft = (id: string, next: Partial<Draft>) =>
  useMapDocStore.setState((s) => {
    const draft = s.drafts[id]
    return draft ? { drafts: { ...s.drafts, [id]: { ...draft, ...next } } } : s
  })

const fromServer = (map: MapResponse): Draft => ({
  name: map.name,
  spec: map.spec,
  token: map.updated_at,
  dirty: false,
  saving: false,
})

/** One pending save per map, shared by every view of it. */
const timers = new Map<string, ReturnType<typeof setTimeout>>()
/** Consecutive failed attempts per map, for the retry backoff. */
const attempts = new Map<string, number>()
/** Waits before the first, second and third retry of a failed save. */
export const RETRY_BACKOFF_MS = [2000, 5000, 15000]
/** Content sent with the current token whose PUT may have committed without a response, per map. */
const unacked = new Map<string, { name: string; spec: MapSpec }[]>()
/** Bumped by `discardDraft`, so a save started before the discard drops its result. */
const generations = new Map<string, number>()
/** The client each map's drafts save through, for a held draft with no mounted hook. */
const clients = new Map<string, QueryClient>()

/** Deep equality where an absent key equals a null one, as the server dumps unset optional fields. */
function sameContent(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a) && a.length !== (b as unknown[]).length) return false
  const ra = a as Record<string, unknown>
  const rb = b as Record<string, unknown>
  const set = (r: Record<string, unknown>) => Object.keys(r).filter((k) => r[k] != null)
  const ka = set(ra)
  const kb = set(rb)
  return ka.length === kb.length && ka.every((k) => rb[k] != null && sameContent(ra[k], rb[k]))
}

/** A failure worth retrying: the server or the network, not a refusal of this request. */
const isTransient = (error: unknown) => !(error instanceof ApiError) || error.status >= 500

async function sendDraft(qc: QueryClient, mapId: string): Promise<void> {
  const clearTimer = () => {
    clearTimeout(timers.get(mapId))
    timers.delete(mapId)
  }
  clearTimer()
  const current = useMapDocStore.getState().drafts[mapId]
  if (!current || !current.dirty || current.saving) return
  setDraft(mapId, { saving: true })
  const generation = generations.get(mapId) ?? 0
  const live = () => (generations.get(mapId) ?? 0) === generation
  try {
    const saved = await putMap(
      qc,
      mapId,
      { updated_at: current.token, name: current.name, spec: current.spec },
      live,
    )
    if (!live()) return
    attempts.delete(mapId)
    unacked.delete(mapId)
    const latest = useMapDocStore.getState().drafts[mapId]
    // Edits made while the PUT was in flight stay dirty and go in the next one.
    const more = !!latest && (latest.spec !== current.spec || latest.name !== current.name)
    setDraft(mapId, { token: saved.updated_at, saving: false, dirty: more })
    if (more) scheduleFlush(qc, mapId)
    else {
      // A newer server copy cached while we saved is the one to show.
      const cached = qc.getQueryData<MapResponse>(mapKeys.detail(mapId))
      if (cached && newerToken(cached.updated_at, saved.updated_at) !== saved.updated_at)
        useMapDocStore.setState((s) => ({
          drafts: { ...s.drafts, [mapId]: fromServer(cached) },
        }))
    }
  } catch (error) {
    if (!live()) return
    if (error instanceof MapConflictError && error.current) {
      clearTimer()
      const theirs = error.current
      const ours = (sent: { name: string; spec: MapSpec } | undefined) =>
        !!sent && theirs.name === sent.name && sameContent(theirs.spec, sent.spec)
      // This PUT, or an earlier one whose response was lost, landed, so only the token is stale.
      if (ours(current) || (unacked.get(mapId) ?? []).some(ours)) {
        unacked.delete(mapId)
        setDraft(mapId, {
          token: theirs.updated_at,
          saving: false,
          dirty: true,
        })
        scheduleFlush(qc, mapId)
        return
      }
      attempts.delete(mapId)
      unacked.delete(mapId)
      useMapDocStore.setState((s) => ({
        drafts: { ...s.drafts, [mapId]: fromServer(theirs) },
      }))
      toast.error(CONFLICT_MESSAGE)
    } else {
      // A transport or server failure may still have committed the PUT.
      if (isTransient(error))
        unacked.set(mapId, [
          ...(unacked.get(mapId) ?? []),
          { name: current.name, spec: current.spec },
        ])
      const saved = isTransient(error)
        ? undefined
        : qc.getQueryData<MapResponse>(mapKeys.detail(mapId))
      const latest = useMapDocStore.getState().drafts[mapId]
      if (saved && latest && current.name !== saved.name) {
        // The server will never take the refused name, so show the saved one unless a newer one was typed.
        const retyped = latest.name !== current.name
        setDraft(mapId, {
          saving: false,
          name: retyped ? latest.name : saved.name,
          dirty: retyped || !sameContent(latest.spec, saved.spec),
        })
      } else setDraft(mapId, { saving: false })
      showApiError(error)
      const tried = attempts.get(mapId) ?? 0
      if (isTransient(error) && tried < RETRY_BACKOFF_MS.length) {
        attempts.set(mapId, tried + 1)
        scheduleFlush(qc, mapId, RETRY_BACKOFF_MS[tried])
      }
    }
  }
}

/** Mounted `useMapDoc` hooks and holds per map. */
const mounts = new Map<string, number>()

/** Drop the draft of a map nobody has open once nothing is pending or saving. */
function dropIfIdle(mapId: string) {
  const draft = useMapDocStore.getState().drafts[mapId]
  if ((mounts.get(mapId) ?? 0) > 0 || !draft || draft.dirty || draft.saving) return
  useMapDocStore.setState((s) => {
    const { [mapId]: _gone, ...drafts } = s.drafts
    return { drafts }
  })
}

async function flushDraft(qc: QueryClient | undefined, mapId: string): Promise<void> {
  if (qc) await sendDraft(qc, mapId)
  dropIfIdle(mapId)
}

function scheduleFlush(qc: QueryClient, mapId: string, delay = SAVE_DEBOUNCE_MS) {
  clients.set(mapId, qc)
  clearTimeout(timers.get(mapId))
  timers.set(
    mapId,
    setTimeout(() => void flushDraft(qc, mapId), delay),
  )
}

function editDraft(qc: QueryClient, mapId: string, next: (d: Draft) => Partial<Draft>) {
  const current = useMapDocStore.getState().drafts[mapId]
  if (!current) return
  attempts.delete(mapId)
  setDraft(mapId, { ...next(current), dirty: true })
  scheduleFlush(qc, mapId)
}

/** Forgets a map's draft, timer and retries without saving. */
export function discardDraft(mapId: string) {
  clearTimeout(timers.get(mapId))
  timers.delete(mapId)
  attempts.delete(mapId)
  unacked.delete(mapId)
  generations.set(mapId, (generations.get(mapId) ?? 0) + 1)
  useMapDocStore.setState((s) => {
    const { [mapId]: _gone, ...drafts } = s.drafts
    return { drafts }
  })
}

/** Keeps a map's draft alive without a mounted view, the last release sends a pending edit. */
export function holdDraft(mapId: string, qc?: QueryClient): () => void {
  if (qc) clients.set(mapId, qc)
  mounts.set(mapId, (mounts.get(mapId) ?? 0) + 1)
  let released = false
  return () => {
    if (released) return
    released = true
    const left = (mounts.get(mapId) ?? 1) - 1
    if (left > 0) mounts.set(mapId, left)
    else mounts.delete(mapId)
    if (left === 0) void flushDraft(clients.get(mapId), mapId)
  }
}

// A reload cannot wait for the debounce.
const warnBeforeUnload = (e: BeforeUnloadEvent) => {
  for (const [id, qc] of clients) void sendDraft(qc, id)
  e.preventDefault()
}
let warning = false
useMapDocStore.subscribe((state) => {
  const unsaved = Object.values(state.drafts).some((d) => d.dirty || d.saving)
  if (unsaved === warning || typeof window === "undefined") return
  warning = unsaved
  if (unsaved) window.addEventListener("beforeunload", warnBeforeUnload)
  else window.removeEventListener("beforeunload", warnBeforeUnload)
})

/** Whether a map has a draft, so edits must go through it. */
export const hasDraft = (mapId: string) => !!useMapDocStore.getState().drafts[mapId]

/** Rename through the shared draft, the same path as `useMapDoc().rename`. */
export function renameDraft(qc: QueryClient, mapId: string, name: string) {
  editDraft(qc, mapId, () => ({ name }))
}

export function useMapDoc(mapId: string) {
  const { data: map, error, refetch } = useMap(mapId, { throwOnError: false })
  const { data: project } = useProject(map?.project_id)
  const qc = useQueryClient()
  const draft = useMapDocStore((s) => s.drafts[mapId])
  const editable = !!project && canEdit(project.effective_role)

  // The last view to unmount sends a pending edit and drops the draft, so a closed map follows the server again.
  useEffect(() => {
    clients.set(mapId, qc)
    return holdDraft(mapId)
  }, [qc, mapId])

  // A deleted map has nothing to save to.
  useEffect(() => {
    if (isNotFound(error)) discardDraft(mapId)
  }, [error, mapId])

  // Follow the server while there is nothing of ours to lose.
  useEffect(() => {
    if (!map) return
    const current = useMapDocStore.getState().drafts[mapId]
    // An older server copy (a refetch that started before our save) never replaces the draft.
    if (
      current &&
      (current.dirty ||
        current.saving ||
        newerToken(map.updated_at, current.token) === current.token)
    )
      return
    useMapDocStore.setState((s) => ({
      drafts: { ...s.drafts, [mapId]: fromServer(map) },
    }))
  }, [map, mapId])

  const edit = useCallback(
    (next: (d: Draft) => Partial<Draft>) => {
      if (editable) editDraft(qc, mapId, next)
    },
    [editable, qc, mapId],
  )

  return {
    map,
    error,
    refetch,
    spec: draft?.spec,
    editable,
    saving: !!draft?.saving,
    update: (fn: (s: MapSpec) => MapSpec) => edit((d) => ({ spec: fn(d.spec) })),
    rename: (name: string) => edit(() => ({ name })),
  }
}
