import {
  Activity,
  ArrowLeftToLine,
  ArrowRightToLine,
  Columns2,
  FileText,
  Folder,
  FolderOpen,
  FolderPlus,
  House,
  Library,
  Map as MapIcon,
  MessageSquare,
  Monitor,
  Moon,
  Plus,
  Rows2,
  Settings,
  Shield,
  Sun,
  Table,
  X,
} from "lucide-react"
import type { QueryClient } from "@tanstack/react-query"
import type { ComponentType } from "react"
import { KEYS } from "@/lib/keys"
import { createProjectReport } from "@/lib/api/queries"
import { openHome } from "@/features/home"
import { openSettings, showDialog } from "@/lib/stores/dialogs"
import {
  descOf,
  kindOf,
  focusedPane,
  isStageEmpty,
  openTab,
  setFocusedFields,
  showChat,
  toggleChatHidden,
  useLayoutStore,
  type TabDescriptor,
  type TabKind,
} from "@/workspace"
import { listPanes, type Edge, type SurfaceRef } from "@/workspace/layout/model"
import { closeSurface } from "@/workspace/stage/close"
import { resolveDrop } from "@/workspace/stage/resolve-drop"
import { resolveSurface, type ResolvedSurface } from "@/workspace/stage/surface"
import { useThemeStore } from "@/lib/theme"

export interface CommandCtx {
  /** Set to the record path when the focused workspace tab is a network. */
  networkPath?: string
  /** Runs are enabled on this deployment. */
  runsEnabled?: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister?: boolean
  /** Whether the workspace route is on screen — gates the Editor and View commands. */
  inWorkspace?: boolean
  /** Project files can be browsed from disk, gates commands that need a real filesystem. */
  localFiles?: boolean
  /** False, or no active project, opens Import network without a project so the dialog creates one. */
  canEditActiveProject?: boolean
  /** Below `md`, where the frame shows chat and editor one at a time and ignores `chatHidden`. */
  isMobile?: boolean
  /** Pane the palette was opened for (a pane's plus); opens go there instead of the default pane. */
  paneId?: string
  /** Open commands go beside the target pane instead of into it (Mod+Enter, Alt+click). */
  beside?: boolean
  /** Route navigation, supplied by the palette (commands have no hook scope). */
  navigate: (to: string) => void
  /** Make a chat session the project's active one, supplied by the palette. */
  selectSession: (projectId: string, sessionId: string) => void
  /** The app's client, supplied by the palette. */
  queryClient: QueryClient
}

/** Opens a surface: beside the target pane when asked, else in the pane the bar is scoped to, else the default target. */
const openFromPalette = (desc: TabDescriptor, c: CommandCtx) => {
  if (c.beside) useLayoutStore.getState().openBeside(desc)
  else openTab(desc, { paneId: c.paneId })
}

const activeProject = () => useLayoutStore.getState().activeProjectId

/** The focused pane and its active tab, which the Editor commands act on. */
const focusedTab = () => {
  const s = useLayoutStore.getState()
  const pane = focusedPane(s)
  const tab = pane?.tabs[pane.active]
  return { s, pane, tab, index: pane?.active ?? -1 }
}

const moveFocusedTab = (delta: number) => {
  const { s, pane, tab, index } = focusedTab()
  if (!pane || !tab) return
  const to = index + delta
  if (to < 0 || to >= pane.tabs.length) return
  s.move(tab.ref, pane.id, to)
}

/** Whether splitting the focused pane's active tab off to `edge` changes the stage. */
const canSplit = (edge: Edge) => {
  const { s, pane, tab } = focusedTab()
  const layout = s.activeProjectId && s.projects[s.activeProjectId]?.history.present
  if (!pane || !tab || !layout) return false
  return (
    resolveDrop(
      layout,
      { type: "pill", ref: tab.ref },
      { type: "edge", paneId: pane.id, edge },
      null,
    ) !== null
  )
}

const splitFocused = (edge: Edge) => {
  const { s, pane, tab } = focusedTab()
  if (pane && tab) s.split(tab.ref, pane.id, edge)
}

/** Group of the open surfaces, listed first on an empty query. */
export const ON_STAGE = "On stage"

export interface Command {
  id: string
  label: string
  group: string
  icon?: ComponentType<{ className?: string }>
  shortcut?: string
  /** The surface an On stage command activates; the bar shows its live name. */
  surface?: ResolvedSurface
  /** Reads live layout-store state, so CommandPalette lists that state among its memo inputs. */
  enabled?: (ctx: CommandCtx) => boolean
  run: (ctx: CommandCtx) => void
}

const inWorkspace = (ctx: CommandCtx) => !!ctx.inWorkspace

/** Static commands. Later features append here; the palette component never changes. */
export const commands: Command[] = [
  {
    id: "create.project",
    label: "New project",
    group: "Create",
    icon: FolderPlus,
    run: (c) => c.navigate("/projects/new"),
  },
  {
    id: "create.network",
    label: "Import network",
    group: "Create",
    icon: Plus,
    run: (c) => {
      const projectId = useLayoutStore.getState().activeProjectId
      showDialog({
        kind: "upload-network",
        projectId: projectId && c.canEditActiveProject ? projectId : undefined,
      })
    },
  },
  {
    id: "create.open",
    label: "Open project",
    group: "Create",
    icon: FolderOpen,
    // The register endpoint only exists with local files.
    enabled: (c) => !!c.localFiles,
    run: () => showDialog({ kind: "open-local" }),
  },

  {
    id: "create.report",
    label: "Create report",
    group: "Create",
    icon: FileText,
    // A report lives inside a project, so outside a workspace there is nothing
    // to create it into.
    enabled: (c) => inWorkspace(c),
    run: (c) => {
      const projectId = useLayoutStore.getState().activeProjectId
      if (!projectId) return
      void createProjectReport(c.queryClient, projectId).then((report) => {
        if (report) openFromPalette({ kind: "report", reportId: report.id, projectId }, c)
      })
    },
  },

  {
    id: "nav.home",
    label: "Home",
    group: "Navigation",
    icon: House,
    enabled: (c) => inWorkspace(c),
    run: (c) => {
      const projectId = activeProject()
      if (!projectId) return
      if (isStageEmpty(useLayoutStore.getState())) openHome(projectId)
      else openFromPalette({ kind: "home", projectId }, c)
    },
  },
  {
    id: "nav.library",
    label: "Library",
    group: "Navigation",
    icon: Library,
    enabled: (c) => inWorkspace(c),
    run: (c) => {
      const projectId = activeProject()
      if (projectId) openFromPalette({ kind: "library", projectId }, c)
    },
  },
  {
    id: "nav.activity",
    label: "Activity",
    group: "Navigation",
    icon: Activity,
    enabled: (c) => inWorkspace(c),
    run: (c) => {
      const projectId = activeProject()
      if (projectId) openFromPalette({ kind: "activity", projectId }, c)
    },
  },
  {
    id: "nav.projects",
    label: "Projects",
    group: "Navigation",
    icon: Folder,
    run: (c) => c.navigate("/projects"),
  },
  {
    id: "nav.settings",
    label: "Settings",
    group: "Navigation",
    icon: Settings,
    run: () => openSettings(),
  },
  {
    id: "nav.admin",
    label: "Administration",
    group: "Navigation",
    icon: Shield,
    enabled: (c) => !!c.canAdminister,
    run: (c) => c.navigate("/admin/users"),
  },

  {
    id: "view.map",
    label: "View: Map",
    group: "View",
    icon: MapIcon,
    // Nothing to draw a map of outside a focused network tab.
    enabled: (c) => !!c.networkPath,
    run: () => setFocusedFields({ section: "map" }),
  },
  {
    id: "view.tables",
    label: "View: Tables",
    group: "View",
    icon: Table,
    enabled: (c) => !!c.networkPath,
    run: () => setFocusedFields({ section: "tables" }),
  },
  {
    id: "chat.toggle",
    label: "Toggle chat",
    group: "View",
    icon: MessageSquare,
    shortcut: KEYS.chat,
    enabled: (c) => inWorkspace(c) && !c.isMobile && !useLayoutStore.getState().chatOnly,
    run: () => toggleChatHidden(),
  },
  {
    id: "editor.close",
    label: "Close editor",
    group: "Editor",
    icon: X,
    enabled: (c) => inWorkspace(c) && !!focusedTab().tab,
    run: () => {
      const { s, tab } = focusedTab()
      if (!tab || !s.activeProjectId) return
      closeSurface({ ref: tab.ref, desc: descOf(tab.ref, s.activeProjectId) })
    },
  },
  {
    id: "editor.moveLeft",
    label: "Move editor left",
    group: "Editor",
    icon: ArrowLeftToLine,
    enabled: (c) => inWorkspace(c) && focusedTab().index > 0,
    run: () => moveFocusedTab(-1),
  },
  {
    id: "editor.moveRight",
    label: "Move editor right",
    group: "Editor",
    icon: ArrowRightToLine,
    enabled: (c) => {
      if (!inWorkspace(c)) return false
      const { pane, tab, index } = focusedTab()
      return !!pane && !!tab && index < pane.tabs.length - 1
    },
    run: () => moveFocusedTab(1),
  },
  {
    id: "editor.splitRight",
    label: "Split editor right",
    group: "Editor",
    icon: Columns2,
    enabled: (c) => inWorkspace(c) && canSplit("right"),
    run: () => splitFocused("right"),
  },
  {
    id: "editor.splitDown",
    label: "Split editor down",
    group: "Editor",
    icon: Rows2,
    enabled: (c) => inWorkspace(c) && canSplit("bottom"),
    run: () => splitFocused("bottom"),
  },
  {
    id: "theme.toggle",
    label: "Toggle dark mode",
    group: "Theme",
    icon: Moon,
    run: () => {
      const { isDark, setTheme } = useThemeStore.getState()
      setTheme(isDark ? "light" : "dark")
    },
  },
  {
    id: "theme.light",
    label: "Theme: light",
    group: "Theme",
    icon: Sun,
    run: () => useThemeStore.getState().setTheme("light"),
  },
  {
    id: "theme.dark",
    label: "Theme: dark",
    group: "Theme",
    icon: Moon,
    run: () => useThemeStore.getState().setTheme("dark"),
  },
  {
    id: "theme.system",
    label: "Theme: system",
    group: "Theme",
    icon: Monitor,
    run: () => useThemeStore.getState().setTheme("system"),
  },
]

/** One command per listed item of a kind; rows that cannot open (a `note`) are skipped. */
export function entityCommands(
  kind: TabKind,
  items: readonly unknown[],
  projectId: string,
): Command[] {
  const explorer = kind.explorer!
  return items.flatMap((item) => {
    const row = explorer.rowOf(item, projectId)
    if (row.note) return []
    return [
      {
        id: `${kind.id}.${kind.key(row.desc)}`,
        label: row.label,
        group: `Open ${kind.id}`,
        icon: kind.Icon,
        run: (c) => openFromPalette(row.desc, c),
      },
    ]
  })
}

/** Make an open surface active and its pane the target, as On stage and its commands do. */
export function activateOnStage(paneId: string, ref: SurfaceRef) {
  const s = useLayoutStore.getState()
  s.activate(ref)
  s.touchPane(paneId)
  // Below md the chat may fill the frame, so bring the stage back for the pick to show.
  s.showEditor()
}

/** One command per open surface, activating it and making its pane the target. */
export function stageCommands(): Command[] {
  const state = useLayoutStore.getState()
  const projectId = state.activeProjectId
  const present = projectId ? state.projects[projectId]?.history.present : undefined
  if (!projectId || !present) return []
  return listPanes(present).flatMap((pane) =>
    pane.tabs.map((t): Command => {
      const surface = resolveSurface(t.ref as SurfaceRef, projectId)
      return {
        id: `stage.${t.ref.kind}.${t.ref.id}`,
        label: surface.token,
        group: ON_STAGE,
        surface,
        icon: surface.desc ? (kindOf(surface.desc) as TabKind).Icon : undefined,
        run: () => activateOnStage(pane.id, t.ref as SurfaceRef),
      }
    }),
  )
}

export function projectCommands(projects: { id: string; name: string }[]): Command[] {
  return projects.map((p) => ({
    id: `project.${p.id}`,
    label: p.name,
    group: "Open project",
    icon: Folder,
    run: (c) => c.navigate(`/projects/${p.id}`),
  }))
}

export function sessionCommands(
  sessions: { id: string; name: string }[],
  projectId: string,
): Command[] {
  return sessions.map((s) => ({
    id: `chat.${s.id}`,
    label: s.name,
    group: "Open chat",
    icon: MessageSquare,
    run: (c) => {
      c.selectSession(projectId, s.id)
      showChat()
    },
  }))
}

/** The commands the given context allows, grouped, dynamic groups first. */
export function groupedCommands(ctx: CommandCtx, dynamic: Command[] = []): [string, Command[]][] {
  const groups = new Map<string, Command[]>()
  for (const cmd of [...dynamic, ...commands]) {
    if (cmd.enabled && !cmd.enabled(ctx)) continue
    const bucket = groups.get(cmd.group)
    if (bucket) bucket.push(cmd)
    else groups.set(cmd.group, [cmd])
  }
  return [...groups]
}
