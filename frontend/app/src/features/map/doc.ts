/** The map draft in a zustand store keyed by map id, saved by a debounced whole-spec PUT. */
import { useCallback, useEffect } from "react"
import { create } from "zustand"
import type { DocumentResponse, MapDocument, MapSpec } from "@/lib/api/types"
import { useQueryClient, type QueryClient } from "@tanstack/react-query"
import { ApiError, isNotFound } from "@/lib/api/errors"
import {
  DocumentConflictError,
  documentKeys,
  isMapDocument,
  newerToken,
  putDocument,
  showApiError,
  toast,
  useDocument,
  useProject,
} from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"

const SAVE_DEBOUNCE_MS = 600
export const CONFLICT_MESSAGE = "Someone else changed this map; your last change was not saved"

interface Draft {
  projectId: string
  name: string
  spec: MapSpec
  /** Whether the user renamed the map here, so a save sends the name. */
  nameDirty: boolean
  /** The version number the draft is based on. */
  token: number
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

const fromServer = (map: MapDocument): Draft => ({
  projectId: map.project_id,
  name: map.name,
  spec: map.body,
  nameDirty: false,
  token: map.version.number,
  dirty: false,
  saving: false,
})

/** One pending save per map, shared by every view of it. */
const timers = new Map<string, ReturnType<typeof setTimeout>>()
/** Consecutive failed attempts per map, for the retry backoff. */
const attempts = new Map<string, number>()
/** Waits before the first, second and third retry of a failed save. */
const RETRY_BACKOFF_MS = [2000, 5000, 15000]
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
    const response = await putDocument(
      qc,
      current.projectId,
      mapId,
      {
        kind: "map",
        version: current.token,
        body: current.spec,
        autosave: true,
        ...(current.nameDirty ? { name: current.name } : {}),
      },
      live,
    )
    if (!live()) return
    const saved = response as MapDocument
    attempts.delete(mapId)
    unacked.delete(mapId)
    const latest = useMapDocStore.getState().drafts[mapId]
    // Edits made while the PUT was in flight stay dirty and go in the next one.
    const more = !!latest && (latest.spec !== current.spec || latest.name !== current.name)
    // A rename typed since stays pending.
    const renamedSince = !!latest && latest.name !== current.name
    setDraft(mapId, {
      token: saved.version.number,
      saving: false,
      dirty: more,
      nameDirty: renamedSince,
      ...(renamedSince ? {} : { name: saved.name }),
    })
    if (more) scheduleFlush(qc, mapId)
    else {
      // A newer server copy cached while we saved is the one to show.
      const cached = qc.getQueryData<DocumentResponse>(documentKeys.detail(mapId))
      if (
        isMapDocument(cached) &&
        newerToken(cached.version.number, saved.version.number) !== saved.version.number
      )
        useMapDocStore.setState((s) => ({
          drafts: { ...s.drafts, [mapId]: fromServer(cached) },
        }))
    }
  } catch (error) {
    if (!live()) return
    if (error instanceof DocumentConflictError && isMapDocument(error.current)) {
      clearTimer()
      const theirs = error.current
      const ours = (sent: { name: string; spec: MapSpec } | undefined) =>
        !!sent &&
        (!current.nameDirty || theirs.name === sent.name) &&
        sameContent(theirs.body, sent.spec)
      // This PUT, or an earlier one whose response was lost, landed, so only the token is stale.
      if (ours(current) || (unacked.get(mapId) ?? []).some(ours)) {
        unacked.delete(mapId)
        setDraft(mapId, {
          token: theirs.version.number,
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
      const cachedDoc = isTransient(error)
        ? undefined
        : qc.getQueryData<DocumentResponse>(documentKeys.detail(mapId))
      const saved = isMapDocument(cachedDoc) ? cachedDoc : undefined
      const latest = useMapDocStore.getState().drafts[mapId]
      if (saved && latest && current.name !== saved.name) {
        // The server will never take the refused name, so show the saved one unless a newer one was typed.
        const retyped = latest.name !== current.name
        setDraft(mapId, {
          saving: false,
          name: retyped ? latest.name : saved.name,
          nameDirty: retyped,
          dirty: retyped || !sameContent(latest.spec, saved.body),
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

/** Sends a map's pending edit and waits for it, resolving whether nothing is left unsaved. */
export async function flushMapDraft(qc: QueryClient, mapId: string): Promise<boolean> {
  for (let round = 0; round < 5; round++) {
    const tokenBefore = useMapDocStore.getState().drafts[mapId]?.token
    await sendDraft(qc, mapId)
    const draft = useMapDocStore.getState().drafts[mapId]
    if (!draft || (!draft.dirty && !draft.saving)) return true
    // A failed send leaves the draft dirty on the same token, so sending again would only repeat it.
    if (draft.dirty && !draft.saving && draft.token === tokenBefore) return false
    if (draft.saving)
      await new Promise<void>((resolve) => {
        const stop = useMapDocStore.subscribe((s) => {
          if (!s.drafts[mapId]?.saving) {
            stop()
            resolve()
          }
        })
      })
  }
  return false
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
  editDraft(qc, mapId, () => ({ name, nameDirty: true }))
}

export function useMapDoc(projectId: string, mapId: string) {
  const { data, error, refetch } = useDocument(projectId, mapId, {
    throwOnError: false,
  })
  const map = isMapDocument(data) ? data : undefined
  const { data: project } = useProject(projectId)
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
    if (current && (current.dirty || current.saving)) return
    // An older server copy (a refetch that started before our save) never replaces the draft.
    if (current && newerToken(map.version.number, current.token) === current.token) {
      // A rename adds no version, so at the same one take a colleague's name and keep the body.
      if (map.version.number === current.token && !current.nameDirty && map.name !== current.name)
        setDraft(mapId, { name: map.name })
      return
    }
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
    rename: (name: string) => edit(() => ({ name, nameDirty: true })),
  }
}
