/** The shell's state, persisted as one record under `pypsa-sidebar` except the palette flag. */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"

/** Recent-project list length. */
export const RECENTS_CAP = 5

/** The views that open from the rail. */
export const VIEW_IDS = ["chats", "explorer"] as const
export type ViewId = (typeof VIEW_IDS)[number]

export interface ShellState {
  /** Visited projects, most recent first, capped at RECENTS_CAP. */
  recentProjects: string[]
  /** Command palette open flag. Never persisted. */
  paletteOpen: boolean
  /** Group the open palette opens surfaces into. Set by a group's plus, cleared when the palette closes. Never persisted. */
  paletteTarget: string | null
  /** Per project id, the view open beside the rail, if any. */
  views: Record<string, ViewId>
  /** The view shown in the sheet below `md`. Never persisted. */
  sheetView: ViewId | null
  openView: (projectId: string, id: ViewId) => void
  closeView: (projectId: string) => void
  setSheetView: (id: ViewId | null) => void
  setPaletteOpen: (open: boolean) => void
  /** Open the palette scoped to a group. */
  openPaletteFor: (groupId: string) => void
  /** Put a project at the head of recents, deduped and capped. */
  visitProject: (projectId: string) => void
}

type ShellData = Pick<ShellState, "recentProjects" | "views">

/** String entries only, deduped, order preserved. */
const cleanIds = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((id): id is string => typeof id === "string"))] : []

const isViewId = (v: unknown): v is ViewId => VIEW_IDS.includes(v as ViewId)

const cleanViews = (v: unknown): Record<string, ViewId> =>
  isRecord(v)
    ? Object.fromEntries(
        Object.entries(v).filter((entry): entry is [string, ViewId] => isViewId(entry[1])),
      )
    : {}

/** Keep what this build understands, default the rest, drop unknown fields. */
export function parseShellState(raw: unknown): ShellData {
  const p = isRecord(raw) ? raw : {}
  return {
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENTS_CAP),
    views: cleanViews(p.views),
  }
}

export const useShellStore = create<ShellState>()(
  persist(
    (set) => ({
      recentProjects: [],
      paletteOpen: false,
      paletteTarget: null,
      views: {},
      sheetView: null,

      openView: (projectId, id) => set((s) => ({ views: { ...s.views, [projectId]: id } })),
      closeView: (projectId) =>
        set((s) => {
          const { [projectId]: _drop, ...views } = s.views
          return { views }
        }),
      setSheetView: (id) => set({ sheetView: id }),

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
      views: s.views,
    })),
  ),
)
