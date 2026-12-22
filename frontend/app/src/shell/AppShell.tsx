/**
 * The application frame, a column of top bar and routed page. Run completion
 * notices and dialogs live here so pages stay pure content.
 */
import { Suspense, useEffect } from "react"
import { Outlet, useLocation } from "react-router"
import { useBaselineTitle } from "@/lib/document-title"
import { useRunCompletionNotices } from "@/features/runs"
import { useProjectId } from "@/workspace"
import { useAuth } from "@/lib/stores/auth"
import { useDialogStore } from "@/lib/stores/dialogs"
import { ShortcutHost, useShortcut } from "@/lib/shortcuts/dispatch"
import { useShellStore } from "./store"
import { AppDialogs } from "./AppDialogs"
import { CommandPalette } from "./CommandPalette"
import { focusComposer, routeHasComposer } from "./composer"
import { RouteFallback } from "./RouteFallback"
import { TitleBar } from "./TitleBar"

/** Root labels by first pathname segment, for the baseline document title. */
const SECTIONS: Record<string, string> = {
  projects: "Projects",
  admin: "Admin",
}

/** The section a pathname belongs to, the key into SECTIONS. */
const sectionOf = (pathname: string): string => pathname.split("/").filter(Boolean)[0] ?? ""

export function AppShell() {
  const { pathname } = useLocation()
  const { runsEnabled } = useAuth()
  // The baseline title for every routed page. A detail page below overrides it.
  useBaselineTitle(SECTIONS[sectionOf(pathname)])
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)
  // The project on screen is the freshest recent.
  const projectId = useProjectId()
  useEffect(() => {
    if (projectId) useShellStore.getState().visitProject(projectId)
  }, [projectId])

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
      <div className="flex h-full min-h-0 flex-col">
        <div className="relative flex min-h-0 flex-1">
          <div className="flex min-w-0 flex-1 flex-col">
            <TitleBar commandBar={<CommandPalette />} />
            <div className="relative flex min-h-0 flex-1 flex-col">
              <main className="flex min-h-0 flex-1 flex-col">
                <Suspense fallback={<RouteFallback />}>
                  <Outlet />
                </Suspense>
              </main>
            </div>
          </div>
        </div>
      </div>
      <AppDialogs />
      <ShortcutHost />
    </>
  )
}
