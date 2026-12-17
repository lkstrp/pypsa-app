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
  /** Pane the open palette opens surfaces into. Set by a pane's plus, cleared when the palette closes. Never persisted. */
  paletteTarget: string | null
  /** The flyout over the stage, one at a time. Never persisted. */
  flyout: "library" | "activity" | null
  /** The open flyout shrunk to a strip while an entry is dragged. Never persisted. */
  flyoutCollapsed: boolean
  setFlyout: (flyout: "library" | "activity" | null) => void
  setFlyoutCollapsed: (collapsed: boolean) => void
  setPaletteOpen: (open: boolean) => void
  /** Open the palette scoped to a pane. */
  openPaletteFor: (paneId: string) => void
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
      flyout: null,
      flyoutCollapsed: false,

      setFlyout: (flyout) => set({ flyout, flyoutCollapsed: false }),
      setFlyoutCollapsed: (collapsed) => set({ flyoutCollapsed: collapsed }),
      setPaletteOpen: (open) =>
        set(open ? { paletteOpen: true } : { paletteOpen: false, paletteTarget: null }),
      openPaletteFor: (paneId) => set({ paletteOpen: true, paletteTarget: paneId }),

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
