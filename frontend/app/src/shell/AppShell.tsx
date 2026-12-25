/**
 * The application frame, with the rail beside the routed page or the top bar above it below `md`.
 * Run completion notices and dialogs live here so pages stay pure content.
 */
import { Suspense, useEffect } from "react"
import { Outlet, useLocation, useNavigate } from "react-router"
import { setViewUsageAction } from "@/lib/api/queries"
import { useBaselineTitle } from "@/lib/document-title"
import { useRunCompletionNotices } from "@/features/runs"
import { useProjectId } from "@/workspace"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { settingsPath } from "@/lib/settings-sections"
import { useAuth } from "@/lib/stores/auth"
import { useDialogStore } from "@/lib/stores/dialogs"
import { ShortcutHost, useShortcut } from "@/lib/shortcuts/dispatch"
import { useShellStore } from "./store"
import { AppDialogs } from "./AppDialogs"
import { CommandPalette } from "./CommandPalette"
import { focusComposer, routeHasComposer } from "./composer"
import { Rail } from "./Rail"
import { RouteFallback } from "./RouteFallback"
import { usePageScope } from "./scope"
import { TitleBar } from "./TitleBar"
import { ViewSheet } from "./ViewHost"

/** Root labels by first pathname segment, for the baseline document title. */
const SECTIONS: Record<string, string> = {
  projects: "Projects",
  admin: "Admin",
  settings: "Settings",
}

/** The section a pathname belongs to, the key into SECTIONS. */
const sectionOf = (pathname: string): string => pathname.split("/").filter(Boolean)[0] ?? ""

export function AppShell() {
  const { pathname } = useLocation()
  const { runsEnabled } = useAuth()
  const isMobile = useIsMobile()
  const scope = usePageScope()
  // The baseline title for every routed page. A detail page below overrides it.
  const isStart = scope.kind === "global" && scope.title === "Start"
  useBaselineTitle(isStart ? "Start" : SECTIONS[sectionOf(pathname)])
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)
  const navigate = useNavigate()
  useEffect(() => {
    setViewUsageAction(() => void navigate(settingsPath("usage")))
    return () => setViewUsageAction(undefined)
  }, [navigate])
  // The project on screen is the freshest recent.
  const projectId = useProjectId()
  useEffect(() => {
    if (projectId) useShellStore.getState().visitProject(projectId)
  }, [projectId])
  // Cleared on the way out, not in, so a sheet opened while its project activates stays.
  const scopeProjectId = scope.kind === "project" ? scope.projectId : undefined
  useEffect(() => () => useShellStore.getState().setSheetView(null), [isMobile, scopeProjectId])

  const inWorkspace = projectId !== undefined
  const hasComposer = routeHasComposer(pathname)
  useShortcut("composer.focus", () => focusComposer(inWorkspace), hasComposer)
  useShortcut("composer.focusSlash", () => focusComposer(inWorkspace), hasComposer)

  useShortcut("shortcuts.list", () => {
    const { open, show, close } = useDialogStore.getState()
    if (open?.kind === "shortcuts") close()
    // Another open dialog keeps its unsaved input, so the list waits until it closes.
    else if (!open) {
      useShellStore.getState().setPaletteOpen(false)
      show({ kind: "shortcuts" })
    }
  })

  return (
    <>
      {/* The one place the outer gap is set; pages and the workspace bring no padding. */}
      <div className="flex h-full min-h-0 flex-col md:flex-row md:gap-(--stage-gap) md:p-(--stage-gap)">
        {/* One slot for both, so crossing md never remounts the page. */}
        {isMobile ? <TitleBar /> : <Rail />}
        <main className="flex min-h-0 min-w-0 flex-1 flex-col max-md:px-(--stage-gap) max-md:pb-(--stage-gap)">
          <Suspense fallback={<RouteFallback />}>
            <Outlet />
          </Suspense>
        </main>
      </div>
      {isMobile && <ViewSheet />}
      <CommandPalette />
      <AppDialogs />
      <ShortcutHost />
    </>
  )
}
