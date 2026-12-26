/** The desktop rail, a slim card of icons on the left edge that widens to hold the open view. */
import { useRef, type CSSProperties, type RefObject } from "react"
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
import { cn } from "@/lib/utils"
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

/** What the view icons show and do, supplied by whatever hosts the view. */
export interface ViewWiring {
  current?: ViewId
  /** Id of the element holding the current view. */
  panelId: string
  /** The view the window closed to make room. */
  shut?: ViewId
  buttons?: RefObject<Partial<Record<ViewId, HTMLElement | null>>>
  onSelect: (id: ViewId) => void
}

/** The rail's entries. Without `views` it has no view icons. */
export function RailNav({
  orientation,
  views,
  onPick,
}: {
  orientation: "vertical" | "horizontal"
  views?: ViewWiring
  /** A link or project row was used. */
  onPick?: () => void
}) {
  const horizontal = orientation === "horizontal"
  const side = horizontal ? "bottom" : "right"
  const scope = usePageScope()
  const { pathname } = useLocation()
  const version = useAppVersion()
  const paletteOpen = useShellStore((s) => s.paletteOpen)
  const setPaletteOpen = useShellStore((s) => s.setPaletteOpen)
  const paletteKey = useShortcutLabel("palette.open")
  const current = (to: string) => (pathname === to ? "page" : undefined)
  const onSettings = isSettingsPath(pathname)
  const projectId = scope.kind === "project" ? scope.projectId : undefined

  return (
    <nav
      aria-label="Rail"
      className={cn(
        "flex shrink-0 items-center gap-1",
        horizontal ? "w-full px-2" : "min-h-0 w-(--rail-width) flex-col py-2",
      )}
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
              onClick={onPick}
            />
          }
        >
          <img src="/favicon.svg" alt="" className="size-5.5 shrink-0" />
        </TooltipTrigger>
        <TooltipContent side={side}>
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
        <ProjectSwitcher projectId={scope.projectId} onPick={onPick} />
      ) : (
        <IconButton
          label="Projects"
          side={side}
          variant="rail"
          size="default"
          aria-current={current("/projects")}
          render={<Link to="/projects" />}
          onClick={onPick}
        >
          <FolderKanban />
        </IconButton>
      )}
      <IconButton
        label="Search and commands"
        shortcut={paletteKey}
        side={side}
        variant="rail"
        size="default"
        aria-haspopup="dialog"
        aria-expanded={paletteOpen}
        onClick={() => setPaletteOpen(!paletteOpen)}
      >
        <Search />
      </IconButton>
      {projectId && views && (
        <>
          <Separator className="my-1 data-[orientation=horizontal]:w-5" />
          {VIEWS.map(({ id, name, Icon }) => {
            const shut = views.shut === id
            return (
              <IconButton
                key={id}
                ref={(node: HTMLElement | null) => {
                  if (views.buttons) views.buttons.current[id] = node
                }}
                label={name}
                side={side}
                variant="rail"
                size="default"
                aria-expanded={views.current === id}
                aria-controls={views.current === id ? views.panelId : undefined}
                aria-description={shut ? CLOSED_HINT : undefined}
                hint={shut ? CLOSED_HINT : undefined}
                data-shut={shut ? "" : undefined}
                onClick={() => views.onSelect(id)}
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
        side={side}
        variant="rail"
        size="default"
        aria-current={onSettings ? "page" : undefined}
        render={<Link to={settingsPath()} replace={onSettings} />}
        onClick={onPick}
      >
        <Settings />
      </IconButton>
      <AccountMenu side={side} onGround={horizontal} />
    </nav>
  )
}

export function Rail() {
  const scope = usePageScope()
  const projectId = scope.kind === "project" ? scope.projectId : undefined
  const open = useShellStore((s) => (projectId ? s.views[projectId] : undefined))
  const closedByWindow = useClosedByWindow("view")
  const wanted = VIEWS.find((v) => v.id === open)
  const view = closedByWindow ? undefined : wanted
  const viewButtons = useRef<Partial<Record<ViewId, HTMLElement | null>>>({})
  const { openView, closeView } = useShellStore.getState()

  return (
    <ShellCard className="shrink-0 flex-row print:hidden">
      <RailNav
        orientation="vertical"
        views={
          projectId
            ? {
                current: view?.id,
                panelId: VIEW_PANEL_ID,
                shut: closedByWindow ? wanted?.id : undefined,
                buttons: viewButtons,
                onSelect: (id) =>
                  wanted?.id === id ? closeView(projectId) : openView(projectId, id),
              }
            : undefined
        }
      />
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
