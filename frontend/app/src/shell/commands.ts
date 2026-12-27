import {
  ArrowLeftToLine,
  ArrowRightToLine,
  Columns2,
  Keyboard,
  FileText,
  Folder,
  FolderOpen,
  FolderPlus,
  House,
  PanelRight,
  MessageSquare,
  Monitor,
  Moon,
  Plus,
  Redo2,
  SquarePen,
  TextCursorInput,
  Undo2,
  ChevronLeft,
  ChevronRight,
  Settings,
  Shield,
  Sun,
  X,
} from "lucide-react"
import type { QueryClient } from "@tanstack/react-query"
import type { ComponentType } from "react"
import type { ShortcutId } from "@/lib/shortcuts/registry"
import { createProjectReport } from "@/lib/api/queries"
import { openHome } from "@/features/home"
import { requestNewChat } from "@/features/assistant"
import { focusComposer } from "./composer"
import { useShellStore } from "./store"
import { VIEWS } from "./views"
import { showDialog } from "@/lib/stores/dialogs"
import { settingsPath } from "@/lib/settings-sections"
import {
  activeSlice,
  descOf,
  refOf,
  kindOf,
  focusedGroup,
  focusedRef,
  canNewGroup,
  canRedo,
  canUndo,
  closeFocusedTab,
  newGroupFromFocused,
  openInNewGroup,
  isStageEmpty,
  openTab,
  setFocusedFields,
  toggleInspector,
  showChat,
  switchTab,
  toggleChatHidden,
  useLayoutStore,
  type SingleDescriptor,
  type TabActionCtx,
  type TabDescriptor,
  type TabKind,
} from "@/workspace"
import { refKey, type SurfaceRef } from "@/workspace/layout/model"
import { redoLayout, undoLayout } from "@/workspace/stage/close"
import { resolveSurface, type ResolvedSurface } from "@/workspace/stage/surface"
import { useThemeStore } from "@/lib/theme"

export interface CommandCtx {
  /** Runs are enabled on this deployment. */
  runsEnabled?: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister?: boolean
  /** Whether the workspace route is on screen — gates the Editor and View commands. */
  inWorkspace?: boolean
  /** A Settings page is on screen, so opening Settings replaces the history entry. */
  onSettings?: boolean
  /** The route mounts the assistant column, so there is a composer to focus. */
  hasComposer?: boolean
  /** Project files can be browsed from disk, gates commands that need a real filesystem. */
  localFiles?: boolean
  /** False, or no active project, opens Import network without a project so the dialog creates one. */
  canEditActiveProject?: boolean
  /** Below `md`, where the frame shows chat and editor one at a time and ignores `chatHidden`. */
  isMobile?: boolean
  /** Group the palette was opened for (a group's plus); opens go there instead of the focused group. */
  groupId?: string
  /** Open commands go into a new group beside the target instead of into it (Mod+Enter, Alt+click). */
  beside?: boolean
  /** Route navigation, supplied by the palette (commands have no hook scope). */
  navigate: (to: string, options?: { replace?: boolean }) => void
  /** Make a chat session the project's active one, supplied by the palette. */
  selectSession: (projectId: string, sessionId: string) => void
  /** The app's client, supplied by the palette. */
  queryClient: QueryClient
}

/** Opens a surface: in a new group beside the target when asked, else in the group the bar is scoped to, else the focused one. */
const openFromPalette = (desc: TabDescriptor, c: CommandCtx) => {
  if (c.beside) openInNewGroup(desc, c.groupId)
  else openTab(desc, { groupId: c.groupId })
}

const activeProject = () => useLayoutStore.getState().activeProjectId

/** The focused group and its active tab, which the Editor commands act on. */
const focusedTab = () => {
  const s = useLayoutStore.getState()
  const group = focusedGroup(s)
  const tab = group?.tabs[group.active]
  return { s, group, tab, index: group?.active ?? -1 }
}

const moveFocusedTab = (delta: number) => {
  const { s, group, tab, index } = focusedTab()
  if (!group || !tab) return
  const to = index + delta
  if (to < 0 || to >= group.tabs.length) return
  s.move(tab.ref, group.id, to)
}

/** Group of the open surfaces, listed first on an empty query. */
export const ON_STAGE = "On stage"

/** Group of the focused tab's own actions, listed right after On stage. */
export const TAB_ACTIONS = "Actions"

/** What Enter does on a row of this group, named in the palette's footer. */
export function enterActionLabel(group: string): string {
  if (group === ON_STAGE) return "Go to tab"
  if (group.startsWith("Open ")) return group
  if (group === COMPARE_WITH) return "Compare"
  return "Run command"
}

export interface Command {
  id: string
  label: string
  group: string
  icon?: ComponentType<{ className?: string }>
  /** The registry id whose live binding the palette shows. */
  shortcutId?: ShortcutId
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
    run: (c) => c.navigate(settingsPath(), { replace: c.onSettings }),
  },
  {
    id: "nav.admin",
    label: "Administration",
    group: "Navigation",
    icon: Shield,
    enabled: (c) => !!c.canAdminister,
    run: (c) => c.navigate("/admin/users"),
  },

  ...VIEWS.map(({ id, name, Icon }): Command => ({
    id: `view.${id}`,
    label: `Open ${name}`,
    group: "View",
    icon: Icon,
    enabled: (c) => inWorkspace(c),
    run: (c) => {
      const projectId = activeProject()
      const shell = useShellStore.getState()
      if (!projectId) return
      if (c.isMobile) shell.openDrawer(projectId, id)
      else shell.openView(projectId, id)
    },
  })),
  {
    id: "chat.toggle",
    label: "Toggle chat",
    group: "View",
    icon: MessageSquare,
    shortcutId: "chat.toggle",
    enabled: (c) => inWorkspace(c) && !c.isMobile && !useLayoutStore.getState().chatOnly,
    run: () => toggleChatHidden(),
  },
  {
    id: "editor.close",
    label: "Close editor",
    group: "Editor",
    icon: X,
    shortcutId: "tab.close",
    enabled: (c) => inWorkspace(c) && !!focusedTab().tab,
    run: () => closeFocusedTab(),
  },
  {
    id: "tab.prev",
    label: "Previous tab",
    group: "Editor",
    icon: ChevronLeft,
    shortcutId: "tab.prev",
    enabled: (c) => inWorkspace(c) && (focusedTab().group?.tabs.length ?? 0) > 1,
    run: () => switchTab(-1),
  },
  {
    id: "tab.next",
    label: "Next tab",
    group: "Editor",
    icon: ChevronRight,
    shortcutId: "tab.next",
    enabled: (c) => inWorkspace(c) && (focusedTab().group?.tabs.length ?? 0) > 1,
    run: () => switchTab(1),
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
      const { group, tab, index } = focusedTab()
      return !!group && !!tab && index < group.tabs.length - 1
    },
    run: () => moveFocusedTab(1),
  },
  {
    id: "editor.newGroup",
    label: "Open in new group",
    group: "Editor",
    icon: Columns2,
    shortcutId: "group.new",
    enabled: (c) => inWorkspace(c) && !c.isMobile && canNewGroup(),
    run: () => newGroupFromFocused(),
  },
  {
    id: "layout.undo",
    label: "Undo layout",
    group: "View",
    icon: Undo2,
    shortcutId: "layout.undo",
    enabled: (c) => inWorkspace(c) && !c.isMobile && canUndo(useLayoutStore.getState()),
    run: () => undoLayout(),
  },
  {
    id: "layout.redo",
    label: "Redo layout",
    group: "View",
    icon: Redo2,
    shortcutId: "layout.redo",
    enabled: (c) => inWorkspace(c) && !c.isMobile && canRedo(useLayoutStore.getState()),
    run: () => redoLayout(),
  },
  {
    id: "chat.new",
    label: "New chat",
    group: "Chat",
    icon: SquarePen,
    shortcutId: "chat.new",
    enabled: (c) => inWorkspace(c) && !!c.canEditActiveProject,
    run: () => {
      const projectId = activeProject()
      if (projectId) requestNewChat(projectId)
    },
  },
  {
    id: "composer.focus",
    label: "Focus composer",
    group: "Chat",
    icon: TextCursorInput,
    shortcutId: "composer.focus",
    enabled: (c) => !!c.hasComposer,
    run: (c) => focusComposer(!!c.inWorkspace),
  },
  {
    id: "shortcuts.list",
    label: "Show keyboard shortcuts",
    group: "Help",
    icon: Keyboard,
    shortcutId: "shortcuts.list",
    run: () => showDialog({ kind: "shortcuts" }),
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

/** Make an open surface active and its group the target, as On stage and its commands do. */
function activateSurface(ref: SurfaceRef) {
  const s = useLayoutStore.getState()
  s.activate(ref)
  // Below md the chat may fill the frame, so bring the stage back for the pick to show.
  s.showEditor()
}

/** Group of the surfaces the focused tab can be compared with, shown under that name. */
const COMPARE_WITH = "Compare with…"

/** Whether a surface can be half of a compare, which neither a compare nor an item can. */
const comparable = (desc: TabDescriptor | null): desc is SingleDescriptor =>
  !!desc && desc.kind !== "compare" && !kindOf(desc).opensBeside

/** One "Compare with" command per other open surface, opening a compare with the focused tab in its group. */
export function compareCommands(): Command[] {
  const state = useLayoutStore.getState()
  const projectId = state.activeProjectId
  const present = projectId ? state.projects[projectId]?.history.present : undefined
  const ref = focusedRef(state)
  const focused = projectId && ref ? descOf(ref, projectId) : null
  if (!projectId || !present || !comparable(focused)) return []
  return present.groups.flatMap((group) =>
    group.tabs.flatMap((t): Command[] => {
      const other = descOf(t.ref, projectId)
      if (!comparable(other) || refKey(t.ref) === refKey(ref!)) return []
      const surface = resolveSurface(t.ref as SurfaceRef, projectId)
      return [
        {
          id: `compare.${t.ref.kind}.${t.ref.id}`,
          label: surface.token,
          group: COMPARE_WITH,
          icon: Columns2,
          surface,
          run: (c) =>
            openTab({ kind: "compare", projectId, a: focused, b: other }, { groupId: c.groupId }),
        },
      ]
    }),
  )
}

/** One command per open surface, activating it and making its group the target. */
export function stageCommands(): Command[] {
  const state = useLayoutStore.getState()
  const projectId = state.activeProjectId
  const present = projectId ? state.projects[projectId]?.history.present : undefined
  if (!projectId || !present) return []
  return present.groups.flatMap((group) =>
    group.tabs.map((t): Command => {
      const surface = resolveSurface(t.ref as SurfaceRef, projectId)
      return {
        id: `stage.${t.ref.kind}.${t.ref.id}`,
        label: surface.token,
        group: ON_STAGE,
        surface,
        icon: surface.desc ? (kindOf(surface.desc) as TabKind).Icon : undefined,
        run: () => activateSurface(t.ref as SurfaceRef),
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

/** The focused tab's commands: the kind's actions, a Show per other section, and Toggle inspector. */
export function tabCommands(desc: TabDescriptor | null, ctx: TabActionCtx): Command[] {
  if (!desc) return []
  const kind = kindOf(desc)
  const own: Command[] = (kind.actions?.(desc, ctx) ?? []).map((a) => ({
    id: `tab.${kind.id}.${a.id}`,
    label: a.label,
    group: TAB_ACTIONS,
    icon: a.icon,
    run: () => a.run(),
  }))

  const raw = activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(desc))]?.fields.section
  // The palette has the explorer row, not the tab's entity, so a default that reads the entity stays unknown.
  const current = kind.sections.some((s) => s.id === raw) ? raw : kind.defaultSection(undefined)
  const shows: Command[] =
    kind.sections.length > 1
      ? kind.sections
          .filter((s) => s.id !== current)
          .map((s) => ({
            id: `tab.section.${s.id}`,
            label: `Show ${s.label}`,
            group: TAB_ACTIONS,
            icon: kind.Icon,
            run: () => setFocusedFields({ section: s.id }),
          }))
      : []

  const inspector: Command[] = kind.inspector.length
    ? [
        {
          id: "tab.inspector",
          label: "Toggle inspector",
          group: TAB_ACTIONS,
          icon: PanelRight,
          shortcutId: "inspector.toggle",
          enabled: (c) => !c.isMobile,
          run: () => toggleInspector(),
        },
      ]
    : []
  return [...own, ...shows, ...inspector]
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
