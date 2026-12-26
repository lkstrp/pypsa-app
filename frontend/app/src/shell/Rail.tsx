/** The desktop rail, a slim card of icons on the left edge that widens to hold the open view. */
import { useRef, type CSSProperties } from "react"
import { FolderKanban, Search, Settings } from "lucide-react"
import { Link, useLocation } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { ShellCard } from "@/components/ui/shell-card"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import { SHELL } from "@/lib/shell-dimensions"
import { isSettingsPath, settingsPath } from "@/lib/settings-sections"
import { useClosedByWindow } from "@/workspace"
import { AccountMenu } from "./AccountMenu"
import { useAppVersion } from "./app-version"
import { ProjectSwitcher } from "./ProjectSwitcher"
import { usePageScope } from "./scope"
import { useShellStore, type ViewId } from "./store"
import { ViewHost } from "./ViewHost"
import { VIEWS } from "./views"

const VIEW_PANEL_ID = "rail-view"
const CLOSED_HINT = "Closed to make room. Returns when the window is wider."

export function Rail() {
  const scope = usePageScope()
  const { pathname } = useLocation()
  const version = useAppVersion()
  const paletteOpen = useShellStore((s) => s.paletteOpen)
  const setPaletteOpen = useShellStore((s) => s.setPaletteOpen)
  const paletteKey = useShortcutLabel("palette.open")
  const current = (to: string) => (pathname === to ? "page" : undefined)
  const onSettings = isSettingsPath(pathname)
  const projectId = scope.kind === "project" ? scope.projectId : undefined
  const open = useShellStore((s) => (projectId ? s.views[projectId] : undefined))
  const closedByWindow = useClosedByWindow("view")
  const wanted = VIEWS.find((v) => v.id === open)
  const view = closedByWindow ? undefined : wanted
  const viewButtons = useRef<Partial<Record<ViewId, HTMLElement | null>>>({})
  const { openView, closeView } = useShellStore.getState()

  return (
    <ShellCard className="shrink-0 flex-row print:hidden">
      <nav
        aria-label="Rail"
        className="flex min-h-0 w-(--rail-width) shrink-0 flex-col items-center gap-1 py-2"
        style={{ "--rail-width": `${SHELL.rail}px` } as CSSProperties}
      >
        <Tooltip>
          <TooltipTrigger
            render={
              <Button
                variant="rail"
                aria-label="Start"
                aria-current={current("/projects/new")}
                render={<Link to="/projects/new" />}
              />
            }
          >
            <img src="/favicon.svg" alt="" className="size-5.5 shrink-0" />
          </TooltipTrigger>
          <TooltipContent side="right">
            <div>
              Start
              {/* Toned from the inverted tooltip's text, as the page's muted ink would not read on it. */}
              {version?.map((line) => (
                <div key={line} className="text-background/75">
                  {line}
                </div>
              ))}
            </div>
          </TooltipContent>
        </Tooltip>
        {scope.kind === "project" ? (
          <ProjectSwitcher projectId={scope.projectId} placement="rail" />
        ) : (
          <IconButton
            label="Projects"
            side="right"
            variant="rail"
            size="default"
            aria-current={current("/projects")}
            render={<Link to="/projects" />}
          >
            <FolderKanban />
          </IconButton>
        )}
        <IconButton
          label="Search and commands"
          shortcut={paletteKey}
          side="right"
          variant="rail"
          size="default"
          aria-haspopup="dialog"
          aria-expanded={paletteOpen}
          onClick={() => setPaletteOpen(!paletteOpen)}
        >
          <Search />
        </IconButton>
        {projectId && (
          <>
            <Separator className="my-1 data-[orientation=horizontal]:w-5" />
            {VIEWS.map(({ id, name, Icon }) => {
              const shut = closedByWindow && wanted?.id === id
              return (
                <IconButton
                  key={id}
                  ref={(node: HTMLElement | null) => {
                    viewButtons.current[id] = node
                  }}
                  label={name}
                  side="right"
                  variant="rail"
                  size="default"
                  aria-expanded={view?.id === id}
                  aria-controls={view?.id === id ? VIEW_PANEL_ID : undefined}
                  aria-description={shut ? CLOSED_HINT : undefined}
                  hint={shut ? CLOSED_HINT : undefined}
                  data-shut={shut ? "" : undefined}
                  onClick={() =>
                    wanted?.id === id ? closeView(projectId) : openView(projectId, id)
                  }
                >
                  <Icon />
                </IconButton>
              )
            })}
          </>
        )}
        <div className="flex-1" />
        <IconButton
          label="Settings"
          side="right"
          variant="rail"
          size="default"
          aria-current={onSettings ? "page" : undefined}
          render={<Link to={settingsPath()} replace={onSettings} />}
        >
          <Settings />
        </IconButton>
        <AccountMenu placement="rail" />
      </nav>
      {projectId && view && (
        <>
          <Separator orientation="vertical" />
          <div
            id={VIEW_PANEL_ID}
            className="flex min-h-0 w-(--view-width) flex-col"
            style={{ "--view-width": `${SHELL.view}px` } as CSSProperties}
          >
            <ViewHost
              projectId={projectId}
              view={view}
              onClose={() => {
                closeView(projectId)
                viewButtons.current[view.id]?.focus()
              }}
              onPick={() => {}}
            />
          </div>
        </>
      )}
    </ShellCard>
  )
}
