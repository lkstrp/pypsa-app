import type { ComponentType } from "react"
import { Activity, House, LayoutGrid, MessageSquare, Settings } from "lucide-react"
import { openHome } from "@/features/home"
import { focusedRef, isStageEmpty, useLayoutStore } from "@/workspace"
import { useAuth } from "@/lib/stores/auth"
import { openSettings, showDialog, useDialogStore } from "@/lib/stores/dialogs"
import { usePageScope } from "./scope"
import { useShellStore } from "./store"

export interface RailEntry {
  id: string
  label: string
  icon: ComponentType<{ className?: string }>
  onSelect: () => void
  /** Set on the entries that toggle a flyout. */
  expanded?: boolean
  /** Set on the entries that open a dialog: whether it is open. */
  dialogOpen?: boolean
  /** Set on the entry whose surface is showing. */
  current?: boolean
}

/** The rail's button entries in order, shared with the mobile menu. The project group is absent on a global page. */
export function useRailEntries(): { project: RailEntry[]; app: RailEntry[] } {
  const scope = usePageScope()
  const flyout = useShellStore((s) => s.flyout)
  const setFlyout = useShellStore((s) => s.setFlyout)
  const { feedbackEnabled } = useAuth()
  const settingsOpen = useDialogStore((s) => s.open?.kind === "settings")
  // No stage renders while chat-only, so Home is not showing then.
  const homeShowing = useLayoutStore(
    (s) => !s.chatOnly && (isStageEmpty(s) || focusedRef(s)?.kind === "home"),
  )

  const toggle = (id: "library" | "activity") => setFlyout(flyout === id ? null : id)
  const project: RailEntry[] =
    scope.kind === "project"
      ? [
          {
            id: "home",
            label: "Home",
            icon: House,
            current: homeShowing,
            onSelect: () => openHome(scope.projectId),
          },
          {
            id: "library",
            label: "Library",
            icon: LayoutGrid,
            expanded: flyout === "library",
            onSelect: () => toggle("library"),
          },
          {
            id: "activity",
            label: "Activity",
            icon: Activity,
            expanded: flyout === "activity",
            onSelect: () => toggle("activity"),
          },
        ]
      : []
  const app: RailEntry[] = [
    ...(feedbackEnabled
      ? [
          {
            id: "feedback",
            label: "Send feedback",
            icon: MessageSquare,
            onSelect: () => showDialog({ kind: "feedback" }),
          },
        ]
      : []),
    {
      id: "settings",
      label: "Settings",
      icon: Settings,
      dialogOpen: settingsOpen,
      onSelect: () => openSettings(),
    },
  ]
  return { project, app }
}
