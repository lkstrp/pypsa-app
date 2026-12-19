/**
 * The application frame, the rail on the left and a column of title bar and
 * routed page on the right.
 * Global concerns like run completion notices and dialogs live here so pages
 * stay pure content.
 */
import { Suspense, useEffect } from "react"
import { Outlet, useLocation } from "react-router"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useBaselineTitle } from "@/lib/document-title"
import { useRunCompletionNotices } from "@/features/runs"
import { useProjectId } from "@/workspace"
import { useAuth } from "@/lib/stores/auth"
import { cn } from "@/lib/utils"
import { useShellStore } from "./store"
import { AppDialogs } from "./AppDialogs"
import { CommandPalette } from "./CommandPalette"
import { Flyout } from "./Flyout"
import { ShellSkeleton } from "./ShellSkeleton"
import { Rail } from "./Rail"
import { usePageScope } from "./scope"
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
  const isMobile = useIsMobile()
  // The baseline title for every routed page. A detail page below overrides it.
  useBaselineTitle(SECTIONS[sectionOf(pathname)])
  // A run outlives the user's attention, so finishing has to announce itself.
  useRunCompletionNotices(runsEnabled)
  // The project on screen is the freshest recent.
  const projectId = useProjectId()
  const scope = usePageScope()
  useEffect(() => {
    if (projectId) useShellStore.getState().visitProject(projectId)
  }, [projectId])

  return (
    <>
      <div className="flex h-full min-h-0 flex-col">
        <div className="relative flex min-h-0 flex-1">
          {!isMobile && <Rail />}
          <div className={cn("flex min-w-0 flex-1 flex-col", !isMobile && "pl-12")}>
            <TitleBar commandBar={<CommandPalette />} />
            <div className="relative flex min-h-0 flex-1 flex-col">
              <main className="flex min-h-0 flex-1 flex-col">
                <Suspense fallback={<ShellSkeleton />}>
                  <Outlet />
                </Suspense>
              </main>
              {/* A global page holds no project's things, so no flyout shows there. */}
              <Flyout projectId={scope.kind === "project" ? scope.projectId : undefined} />
            </div>
          </div>
        </div>
      </div>
      <AppDialogs />
    </>
  )
}
