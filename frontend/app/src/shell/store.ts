/** The shell's state, persisted as one record under `pypsa-sidebar` except the palette flag. */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"

/** Recent-project list length. */
export const RECENTS_CAP = 5

export interface ShellState {
  /** Visited projects, most recent first, capped at RECENTS_CAP. */
  recentProjects: string[]
  /** Command palette open flag. Never persisted. */
  paletteOpen: boolean
  /** Group the open palette opens surfaces into. Set by a group's plus, cleared when the palette closes. Never persisted. */
  paletteTarget: string | null
  setPaletteOpen: (open: boolean) => void
  /** Open the palette scoped to a group. */
  openPaletteFor: (groupId: string) => void
  /** Put a project at the head of recents, deduped and capped. */
  visitProject: (projectId: string) => void
}

type ShellData = Pick<ShellState, "recentProjects">

/** String entries only, deduped, order preserved. */
const cleanIds = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((id): id is string => typeof id === "string"))] : []

/** Keep what this build understands, default the rest, drop unknown fields. */
export function parseShellState(raw: unknown): ShellData {
  const p = isRecord(raw) ? raw : {}
  return {
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENTS_CAP),
  }
}

export const useShellStore = create<ShellState>()(
  persist(
    (set) => ({
      recentProjects: [],
      paletteOpen: false,
      paletteTarget: null,

      setPaletteOpen: (open) =>
        set(open ? { paletteOpen: true } : { paletteOpen: false, paletteTarget: null }),
      openPaletteFor: (groupId) => set({ paletteOpen: true, paletteTarget: groupId }),

      visitProject: (projectId) =>
        set((s) =>
          s.recentProjects[0] === projectId
            ? s
            : {
                recentProjects: [
                  projectId,
                  ...s.recentProjects.filter((id) => id !== projectId),
                ].slice(0, RECENTS_CAP),
              },
        ),
    }),
    persisted<ShellState, ShellData>("pypsa-sidebar", parseShellState, (s) => ({
      recentProjects: s.recentProjects,
    })),
  ),
)
