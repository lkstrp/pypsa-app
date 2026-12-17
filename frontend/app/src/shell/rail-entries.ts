import type { ComponentType } from "react"
import { Activity, House, Library, MessageSquare, Settings } from "lucide-react"
import { openHome } from "@/features/home"
import { useAuth } from "@/lib/stores/auth"
import { openSettings, showDialog } from "@/lib/stores/dialogs"
import { usePageScope } from "./scope"
import { useShellStore } from "./store"

export interface RailEntry {
  id: string
  label: string
  icon: ComponentType<{ className?: string }>
  onSelect: () => void
  /** Set on the entries that toggle a flyout. */
  expanded?: boolean
}

/** The rail's button entries in order, shared with the mobile menu. The project group is absent on a global page. */
export function useRailEntries(): { project: RailEntry[]; app: RailEntry[] } {
  const scope = usePageScope()
  const flyout = useShellStore((s) => s.flyout)
  const setFlyout = useShellStore((s) => s.setFlyout)
  const { feedbackEnabled } = useAuth()

  const toggle = (id: "library" | "activity") => setFlyout(flyout === id ? null : id)
  const project: RailEntry[] =
    scope.kind === "project"
      ? [
          { id: "home", label: "Home", icon: House, onSelect: () => openHome(scope.projectId) },
          {
            id: "library",
            label: "Library",
            icon: Library,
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
    { id: "settings", label: "Settings", icon: Settings, onSelect: () => openSettings() },
  ]
  return { project, app }
}
