/** The map draft in a zustand store keyed by map id, saved by a debounced whole-spec PUT. */
import { useCallback, useEffect } from "react"
import { create } from "zustand"
import type { MapResponse, MapSpec } from "@/lib/api/types"
import { useQueryClient, type QueryClient } from "@tanstack/react-query"
import { MapConflictError, putMap, toast, useMap, useProject } from "@/lib/api/queries"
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

async function sendDraft(qc: QueryClient, mapId: string): Promise<void> {
  const clearTimer = () => {
    clearTimeout(timers.get(mapId))
    timers.delete(mapId)
  }
  clearTimer()
  const current = useMapDocStore.getState().drafts[mapId]
  if (!current || !current.dirty || current.saving) return
  setDraft(mapId, { saving: true })
  try {
    const saved = await putMap(qc, mapId, {
      updated_at: current.token,
      name: current.name,
      spec: current.spec,
    })
    const latest = useMapDocStore.getState().drafts[mapId]
    // Edits made while the PUT was in flight stay dirty and go in the next one.
    const more = !!latest && (latest.spec !== current.spec || latest.name !== current.name)
    setDraft(mapId, { token: saved.updated_at, saving: false, dirty: more })
    if (more) scheduleFlush(qc, mapId)
  } catch (error) {
    if (error instanceof MapConflictError && error.current) {
      clearTimer()
      useMapDocStore.setState((s) => ({
        drafts: { ...s.drafts, [mapId]: fromServer(error.current!) },
      }))
      toast.error(CONFLICT_MESSAGE)
    } else {
      setDraft(mapId, { saving: false })
      toast.error("Could not save the map")
    }
  }
}

/** How many mounted `useMapDoc` hooks read each map. */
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

async function flushDraft(qc: QueryClient, mapId: string): Promise<void> {
  await sendDraft(qc, mapId)
  dropIfIdle(mapId)
}

function scheduleFlush(qc: QueryClient, mapId: string) {
  clearTimeout(timers.get(mapId))
  timers.set(
    mapId,
    setTimeout(() => void flushDraft(qc, mapId), SAVE_DEBOUNCE_MS),
  )
}

function editDraft(qc: QueryClient, mapId: string, next: (d: Draft) => Partial<Draft>) {
  const current = useMapDocStore.getState().drafts[mapId]
  if (!current) return
  setDraft(mapId, { ...next(current), dirty: true })
  scheduleFlush(qc, mapId)
}

/** Whether a map has a draft, so edits must go through it. */
export const hasDraft = (mapId: string) => !!useMapDocStore.getState().drafts[mapId]

/** Rename through the shared draft, the same path as `useMapDoc().rename`. */
export function renameDraft(qc: QueryClient, mapId: string, name: string) {
  editDraft(qc, mapId, () => ({ name }))
}

export function useMapDoc(mapId: string) {
  const { data: map } = useMap(mapId, { throwOnError: false })
  const { data: project } = useProject(map?.project_id)
  const qc = useQueryClient()
  const draft = useMapDocStore((s) => s.drafts[mapId])
  const editable = !!project && canEdit(project.effective_role)

  // The last view to unmount sends a pending edit and drops the draft, so a closed map follows the server again.
  useEffect(() => {
    mounts.set(mapId, (mounts.get(mapId) ?? 0) + 1)
    return () => {
      const left = (mounts.get(mapId) ?? 1) - 1
      if (left > 0) mounts.set(mapId, left)
      else mounts.delete(mapId)
      if (left === 0) void flushDraft(qc, mapId)
    }
  }, [qc, mapId])

  // Follow the server while there is nothing of ours to lose.
  useEffect(() => {
    if (!map) return
    const current = useMapDocStore.getState().drafts[mapId]
    // An older server copy (a refetch that started before our save) never replaces the draft.
    if (
      current &&
      (current.dirty || current.saving || Date.parse(map.updated_at) <= Date.parse(current.token))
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
    spec: draft?.spec,
    editable,
    saving: !!draft?.saving,
    update: (fn: (s: MapSpec) => MapSpec) => edit((d) => ({ spec: fn(d.spec) })),
    rename: (name: string) => edit(() => ({ name })),
  }
}
