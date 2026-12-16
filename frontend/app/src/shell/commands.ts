import {
  ArrowLeftToLine,
  ArrowRightToLine,
  Columns2,
  FileText,
  Folder,
  FolderOpen,
  Map as MapIcon,
  MessageSquare,
  Monitor,
  Moon,
  PanelLeft,
  PanelRight,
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
import { createProjectReport } from "@/lib/api/queries"
import { KEYS } from "@/lib/keys"
import { openSettings, showDialog } from "@/stores/dialogs"
import {
  descOf,
  focusedPane,
  isStageEmpty,
  openTab,
  setFocusedFields,
  showChat,
  toggleChat,
  useLayoutStore,
  type TabDescriptor,
  type TabKind,
} from "@/workspace"
import type { Edge } from "@/workspace/layout/model"
import { closeSurface } from "@/workspace/stage/close"
import { resolveDrop } from "@/workspace/stage/resolve-drop"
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
  /** Pane the palette was opened for (a pane's plus); opens go there instead of the default pane. */
  paneId?: string
  /** Route navigation, supplied by the palette (commands have no hook scope). */
  navigate: (to: string) => void
  /** Expand or collapse the sidebar, supplied by the palette. */
  toggleSidebar: () => void
  /** Make a chat session the project's active one, supplied by the palette. */
  selectSession: (projectId: string, sessionId: string) => void
  /** The app's client, supplied by the palette. */
  queryClient: QueryClient
}

/** Opens a surface, in the pane the palette is scoped to when it is. */
const openFromPalette = (desc: TabDescriptor, paneId?: string) => openTab(desc, { paneId })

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

export interface Command {
  id: string
  label: string
  group: string
  icon?: ComponentType<{ className?: string }>
  shortcut?: string
  /** Reads live layout-store state, so CommandPalette lists that state among its memo inputs. */
  enabled?: (ctx: CommandCtx) => boolean
  run: (ctx: CommandCtx) => void
}

const inWorkspace = (ctx: CommandCtx) => !!ctx.inWorkspace

/** Static commands. Later features append here; the palette component never changes. */
export const commands: Command[] = [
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
        if (report) openFromPalette({ kind: "report", reportId: report.id, projectId }, c.paneId)
      })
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
    id: "panel.sidebar",
    label: "Toggle sidebar",
    group: "View",
    icon: PanelLeft,
    shortcut: KEYS.sidebar,
    run: (c) => c.toggleSidebar(),
  },
  {
    id: "panel.chat",
    label: "Toggle chat",
    group: "View",
    icon: PanelRight,
    shortcut: KEYS.chat,
    enabled: (c) => inWorkspace(c) && !isStageEmpty(useLayoutStore.getState()),
    run: () => toggleChat(),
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
        run: (c) => openFromPalette(row.desc, c.paneId),
      },
    ]
  })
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

/** Static + dynamic commands the given context allows, grouped in declaration order. */
export function groupedCommands(ctx: CommandCtx, dynamic: Command[] = []): [string, Command[]][] {
  const groups = new Map<string, Command[]>()
  for (const cmd of [...commands, ...dynamic]) {
    if (cmd.enabled && !cmd.enabled(ctx)) continue
    const bucket = groups.get(cmd.group)
    if (bucket) bucket.push(cmd)
    else groups.set(cmd.group, [cmd])
  }
  return [...groups]
}
