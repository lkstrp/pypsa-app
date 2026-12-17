/** The title bar's project switcher: the project name as a trigger opening a popover of projects and project actions. */
import { useState } from "react"
import { Check, FolderPlus, Loader2, Settings } from "lucide-react"
import { useNavigate } from "react-router"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { useNewProject } from "@/features/projects"
import { PROJECT_NAME_LOOKUP, buildFilterQ, useProject, useProjects } from "@/lib/api/queries"
import { useDebounced } from "@/lib/use-debounced"
import { showDialog } from "@/lib/stores/dialogs"
import { useRecentProjects } from "./recent-projects"

const ROW =
  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-accent focus-visible:bg-accent focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50"

/** `projectId` comes from the URL, so the switcher names the project before the lazy workspace makes it active. */
export function ProjectSwitcher({ projectId }: { projectId: string }) {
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
  const { start, starting } = useNewProject()

  const current =
    recents.find((p) => p.id === projectId)?.name ??
    all?.find((p) => p.id === projectId)?.name ??
    detail

  // Gate on the unanswered state, not missing `data`, so an errored lookup still renders the switcher.
  if (isPending && current === undefined) return null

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
      <PopoverTrigger
        render={
          <Button
            variant="ghost"
            size="sm"
            aria-label="Switch project"
            className="min-w-0 shrink justify-start"
          />
        }
      >
        <span className="truncate">{current ?? "Open a project"}</span>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-64 gap-1 p-1.5">
        <Input
          type="search"
          aria-label="Search projects"
          placeholder="Search projects…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="mb-1 h-8"
        />
        {!needle && rows.length > 0 && (
          <div className="px-2 pt-1 text-xs text-muted-foreground">Recent</div>
        )}
        {rows.map((p) => (
          <button
            key={p.id}
            type="button"
            aria-current={p.id === projectId ? "true" : undefined}
            className={ROW}
            onClick={() => go(`/projects/${p.id}`)}
          >
            {p.id === projectId ? <Check className="size-4" /> : <span className="size-4" />}
            <span className="truncate">{p.name}</span>
          </button>
        ))}
        {needle && rows.length === 0 && (
          <div className="px-2 py-1.5 text-muted-foreground">No projects match</div>
        )}
        <div className="my-1 h-px bg-border" />
        <button type="button" className={ROW} onClick={() => go("/projects")}>
          <span className="size-4" />
          All projects
        </button>
        <button
          type="button"
          className={ROW}
          disabled={starting}
          onClick={() => {
            close()
            start()
          }}
        >
          {starting ? (
            <Loader2 className="size-4 animate-spin" />
          ) : (
            <FolderPlus className="size-4" />
          )}
          Create project
        </button>
        {projectId && (
          <button
            type="button"
            className={ROW}
            onClick={() => {
              close()
              showDialog({ kind: "edit-project", projectId })
            }}
          >
            <Settings className="size-4" />
            Project settings
          </button>
        )}
      </PopoverContent>
    </Popover>
  )
}
