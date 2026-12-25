/** The Explorer's closed kind sections per project, kept in memory so a reload opens them all. */
import { create } from "zustand"
import type { TabKindId } from "@/workspace"

interface Folds {
  closed: Readonly<Record<string, readonly TabKindId[]>>
  toggle(projectId: string, kind: TabKindId): void
}

export const useFolds = create<Folds>()((set) => ({
  closed: {},
  toggle: (projectId, kind) =>
    set((s) => {
      const was = s.closed[projectId] ?? []
      const next = was.includes(kind) ? was.filter((k) => k !== kind) : [...was, kind]
      return { closed: { ...s.closed, [projectId]: next } }
    }),
}))
