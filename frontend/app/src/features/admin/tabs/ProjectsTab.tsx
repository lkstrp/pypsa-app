import { FolderOpen } from "lucide-react"
import { useNavigate } from "react-router"
import type { ListColumn } from "@/components/list-controls"
import { ListPage } from "@/components/list-page"
import { adminProjectsQuery } from "@/lib/api/queries"
import type { AdminProjectResponse } from "@/lib/api/types"
import { createdColumn, ProjectNameCell } from "@/features/projects"

const plural = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`

/** "1 run · 2 reports", zero counts dropped. */
const contentsLabel = (p: AdminProjectResponse) => {
  const parts = [
    p.run_count > 0 && plural(p.run_count, "run"),
    p.report_count > 0 && plural(p.report_count, "report"),
    p.session_count > 0 && plural(p.session_count, "chat"),
  ].filter(Boolean)
  return parts.length ? parts.join(" · ") : "–"
}

const PROJECT_COLUMNS: ListColumn<AdminProjectResponse>[] = [
  {
    value: "owners",
    label: "Owners",
    className: "hidden md:table-cell",
    cell: (p) => p.owners.map((o) => o.username).join(", "),
  },
  {
    value: "members",
    label: "Members",
    className: "hidden md:table-cell",
    numeric: true,
    cell: (p) => p.member_count,
  },
  {
    value: "contents",
    label: "Contents",
    className: "hidden md:table-cell",
    cellClassName: "text-muted-foreground",
    cell: (p) => contentsLabel(p),
  },
  createdColumn({ className: "hidden lg:table-cell" }),
]

export function ProjectsTab() {
  const navigate = useNavigate()
  return (
    <ListPage
      storageKey="admin:projects"
      query={adminProjectsQuery}
      columns={PROJECT_COLUMNS}
      sort={{ by: "created_at" }}
      noun="project"
      searchPlaceholder="Search projects…"
      primary={{
        header: "Name",
        sortField: "name",
        // Takes the leftover width on a phone, so long names end in an ellipsis.
        className: "max-md:w-full max-md:max-w-0",
        cell: (p) => <ProjectNameCell project={p} showVisibility />,
      }}
      rowKey={(p) => p.id}
      onRowClick={(p) => navigate(`/projects/${p.id}`)}
      empty={{ icon: FolderOpen, title: "No projects on this server." }}
      filteredEmpty="No projects match this filter."
      toolbarWhenEmpty
    />
  )
}
