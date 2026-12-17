import { useMemo } from "react"
import { create } from "zustand"
import type { LayoutPart } from "@/lib/api/types"

export interface PendingEntry {
  key: string
  sessionId: string
  part: LayoutPart
}

interface PendingStore {
  /** The layout held back for each project; a newer one replaces it. Not persisted. */
  entries: Record<string, PendingEntry>
}

export const usePendingStore = create<PendingStore>(() => ({ entries: {} }))

export const getPending = (projectId: string): PendingEntry | undefined =>
  usePendingStore.getState().entries[projectId]

export function setPending(projectId: string, entry: PendingEntry) {
  usePendingStore.setState((s) => ({
    entries: { ...s.entries, [projectId]: entry },
  }))
}

export function clearPending(projectId: string) {
  usePendingStore.setState((s) => {
    if (!s.entries[projectId]) return s
    const { [projectId]: _dropped, ...entries } = s.entries
    return { entries }
  })
}

/** The held layout of a project, for the New layout ready chip. */
export function usePendingLayout(projectId: string): { key: string } | null {
  const key = usePendingStore((s) => s.entries[projectId]?.key)
  return useMemo(() => (key === undefined ? null : { key }), [key])
}
