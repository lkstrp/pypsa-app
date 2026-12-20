import { Link } from "react-router"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Surface } from "@/components/ui/surface"
import { formatRelativeShort } from "@/lib/format"
import { ROLE_LABEL } from "@/lib/roles"
import { useRecentProjects } from "./recent-projects"

const SHOWN = 3

/**
 * The start screen's recent projects: a few rows and a link to the whole list.
 * Its own boundary keeps a failed project-list read in the footer, so the composer stays usable.
 */
export function StartRecents() {
  return (
    <QueryBoundary>
      <RecentRows />
    </QueryBoundary>
  )
}

function RecentRows() {
  const { projects } = useRecentProjects()
  if (projects.length === 0) return null
  return (
    <section aria-label="Recent projects" className="flex w-full flex-col gap-1">
      <div className="flex items-center justify-between px-3 text-panel">
        <h2 className="font-medium text-muted-foreground">Recent projects</h2>
        <Link to="/projects" className="text-muted-foreground hover:text-foreground">
          All projects
        </Link>
      </div>
      <ul className="flex flex-col">
        {projects.slice(0, SHOWN).map((p) => (
          <li key={p.id}>
            <Surface
              variant="row"
              render={<Link to={`/projects/${p.id}`} />}
              className="flex items-center gap-3 px-3 py-2 text-panel"
            >
              <span className="min-w-0 flex-1 truncate font-medium">{p.name}</span>
              <span className="shrink-0 text-2xs text-muted-foreground">
                {ROLE_LABEL[p.effective_role]}
              </span>
              <span className="w-20 shrink-0 text-right text-2xs text-muted-foreground">
                {formatRelativeShort(p.updated_at)}
              </span>
            </Surface>
          </li>
        ))}
      </ul>
    </section>
  )
}
