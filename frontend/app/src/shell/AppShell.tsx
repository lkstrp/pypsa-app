/**
 * The application frame, the rail on the left and a column of title bar and
 * routed page on the right.
 * Global concerns like run completion notices and dialogs live here so pages
 * stay pure content.
 */
import { cn } from "@/lib/utils"
import { Suspense, useEffect, useState } from "react"
import { Outlet, useLocation } from "react-router"
import { ExternalLink, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { PageSkeleton } from "@/components/skeletons"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useBaselineTitle } from "@/lib/document-title"
import { GITHUB_ISSUES_URL } from "@/lib/links"
import { readString, writeString } from "@/lib/storage"
import { useRunCompletionNotices } from "@/features/runs"
import { useProjectId } from "@/workspace"
import { useAuth } from "@/lib/stores/auth"
import { useShellStore } from "./store"
import { AppDialogs } from "./AppDialogs"
import { CommandPalette } from "./CommandPalette"
import { Flyout } from "./Flyout"
import { Rail } from "./Rail"
import { usePageScope } from "./scope"
import { TitleBar } from "./TitleBar"

const BANNER_KEY = "pypsa-dev-banner-dismissed"

/** Pre-1.0 notice above everything. Dismissal sticks per browser. */
function DevBanner() {
  const [shown, setShown] = useState(() => readString(BANNER_KEY) !== "1")
  if (!shown) return null

  const dismiss = () => {
    writeString(BANNER_KEY, "1")
    setShown(false)
  }

  return (
    <div className="relative flex shrink-0 items-center justify-center bg-primary px-8 py-1.5 text-center text-panel text-primary-foreground print:hidden">
      <span>
        This app is in early development. Report bugs or suggest features by opening an{" "}
        <a
          href={GITHUB_ISSUES_URL}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 underline underline-offset-2"
        >
          issue
          <ExternalLink className="size-3" />
        </a>
        .
      </span>
      <IconButton
        label="Dismiss"
        onClick={dismiss}
        variant="inverse"
        size="icon-xs"
        className="absolute right-2"
      >
        <X className="size-4" />
      </IconButton>
    </div>
  )
}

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
  const inWorkspace = projectId !== undefined
  useEffect(() => {
    if (projectId) useShellStore.getState().visitProject(projectId)
  }, [projectId])

  return (
    <>
      <div className="flex h-full min-h-0 flex-col">
        <DevBanner />
        <div className="flex min-h-0 flex-1 bg-ground">
          {!isMobile && <Rail />}
          <div className="flex min-w-0 flex-1 flex-col bg-ground">
            <TitleBar commandBar={<CommandPalette />} />
            <div className="relative flex min-h-0 flex-1 flex-col">
              <main className={cn("flex min-h-0 flex-1 flex-col", !inWorkspace && "bg-editor")}>
                <Suspense fallback={<PageSkeleton />}>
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
