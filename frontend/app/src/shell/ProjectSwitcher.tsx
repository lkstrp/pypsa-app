/** The project switcher, a popover of projects and actions opened from the rail or the phone's title bar. */
import { useState } from "react"
import { Check, ChevronsUpDown, Folder, FolderKanban, FolderPlus, Settings } from "lucide-react"
import { useNavigate } from "react-router"
import pypsaLogo from "@/assets/pypsa-logo.svg"
import { Button } from "@/components/ui/button"
import { SearchInput } from "@/components/list-controls"
import { Item } from "@/components/ui/item"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { PROJECT_NAME_LOOKUP, buildFilterQ, useProject, useProjects } from "@/lib/api/queries"
import { formatRelativeShort } from "@/lib/format"
import { ROLE_LABEL } from "@/lib/roles"
import { Separator } from "@/components/ui/separator"
import { Surface } from "@/components/ui/surface"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useDebounced } from "@/lib/use-debounced"
import { cn } from "@/lib/utils"
import { showDialog } from "@/lib/stores/dialogs"
import { useRecentProjects } from "./recent-projects"

const rowButton = <button type="button" />

/** The first user-perceived character, as a flag or a joined emoji spans several code points. */
const firstGrapheme = (name: string) =>
  new Intl.Segmenter().segment(name).containing(0)?.segment ?? ""

/** `projectId` comes from the URL, so the switcher names the project before the lazy workspace makes it active. */
export function ProjectSwitcher({
  projectId,
  placement = "bar",
}: {
  projectId: string
  placement?: "bar" | "rail"
}) {
  const rail = placement === "rail"
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")
  const { projects: recents, isPending } = useRecentProjects()
  const all = useProjects().data?.data
  // The name lookup holds one page, so a search asks the server to reach every project.
  const searchQ = buildFilterQ(useDebounced(query, 200), {})
  const searched = useProjects(
    { ...PROJECT_NAME_LOOKUP, filter_q: searchQ },
    { enabled: searchQ !== undefined },
  ).data?.data
  // Decorative observer, a project 404 belongs to the workspace boundary.
  const detail = useProject(projectId, { throwOnError: false }).data?.name

  const current =
    recents.find((p) => p.id === projectId)?.name ??
    all?.find((p) => p.id === projectId)?.name ??
    detail

  // Gate on the unanswered state, not missing `data`, so an errored lookup still renders the switcher.
  // The rail keeps its trigger regardless, so the icons below never jump.
  if (!rail && isPending && current === undefined) return null

  const needle = query.trim().toLowerCase()
  // Until the server answers the latest keystroke, the last answer is narrowed in the browser.
  const pool = (searchQ !== undefined && searched) || all || []
  const rows = needle ? pool.filter((p) => p.name.toLowerCase().includes(needle)) : recents

  const close = () => {
    setOpen(false)
    setQuery("")
  }
  const go = (to: string) => {
    close()
    navigate(to)
  }

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) setQuery("")
      }}
    >
      {rail ? (
        <Tooltip>
          <TooltipTrigger
            render={
              <PopoverTrigger render={<Button variant="rail" aria-label="Switch project" />} />
            }
          >
            <Surface
              variant="mark"
              render={<span />}
              className="flex size-6.5 items-center justify-center text-xs font-semibold text-foreground"
            >
              {current ? firstGrapheme(current).toUpperCase() : <Folder className="size-3.5" />}
            </Surface>
          </TooltipTrigger>
          <TooltipContent side="right">
            {current ? `${current}: switch project` : "Switch project"}
          </TooltipContent>
        </Tooltip>
      ) : (
        <PopoverTrigger
          render={
            <Button
              variant="bar"
              size="sm"
              aria-label="Switch project"
              className="h-7 min-w-0 shrink justify-start gap-1 px-1.5"
            />
          }
        >
          <span className="truncate font-semibold text-foreground">
            {current ?? "Open a project"}
          </span>
          <ChevronsUpDown className="size-3.5 shrink-0 text-muted-foreground" />
        </PopoverTrigger>
      )}
      <PopoverContent
        variant="panel"
        side={rail ? "right" : "bottom"}
        align="start"
        className="w-85"
      >
        <div className="p-2">
          <SearchInput
            type="search"
            aria-label="Search projects"
            placeholder="Search projects…"
            value={query}
            onChange={setQuery}
            inputClassName="h-8"
          />
        </div>
        {!needle && rows.length > 0 && (
          <div className="px-3 py-0.5 text-xs text-muted-foreground">Recent</div>
        )}
        <div className="flex flex-col px-1 pb-1">
          {rows.map((p) => {
            const current = p.id === projectId
            return (
              <Item
                key={p.id}
                variant="panel"
                render={rowButton}
                aria-current={current ? "true" : undefined}
                className="flex-nowrap text-left"
                onClick={() => go(`/projects/${p.id}`)}
              >
                <span className="flex size-3.5 shrink-0 items-center justify-center">
                  <span className="size-2 rounded-full bg-muted-foreground" />
                </span>
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate">{p.name}</span>
                  <span className="truncate text-xs text-muted-foreground">
                    {ROLE_LABEL[p.effective_role]}
                  </span>
                </span>
                {current ? (
                  <Check className="size-3.5 shrink-0" />
                ) : (
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {formatRelativeShort(p.updated_at)}
                  </span>
                )}
              </Item>
            )
          })}
        </div>
        {needle && rows.length === 0 && (
          <div className="px-3 py-1.5 text-muted-foreground">No projects match</div>
        )}
        <Separator className="mt-1" />
        <div className={cn("py-1", rail && "px-1")}>
          <Item variant="panel" render={rowButton} onClick={() => go("/projects")}>
            {/* On the rail the logo means Start. */}
            {rail ? (
              <FolderKanban className="size-3.5" />
            ) : (
              <img src={pypsaLogo} alt="" className="size-3.5" />
            )}
            All projects
          </Item>
          <Item variant="panel" render={rowButton} onClick={() => go("/projects/new")}>
            <FolderPlus className="size-3.5" />
            New project
          </Item>
          {projectId && (
            <Item
              variant="panel"
              render={rowButton}
              onClick={() => {
                close()
                showDialog({ kind: "edit-project", projectId })
              }}
            >
              <Settings className="size-3.5" />
              Project settings
            </Item>
          )}
        </div>
      </PopoverContent>
    </Popover>
  )
}
