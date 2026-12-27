import {
  Folder,
  FolderOpen,
  FolderPlus,
  History,
  MoreHorizontal,
  Pencil,
  Trash2,
  Users,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { ListColumn } from "@/components/list-controls"
import { ListPage, ListShell } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import type { ProjectResponse } from "@/lib/api/types"
import { projectsQuery } from "@/lib/api/queries"
import { useNavigate } from "react-router"
import { canOwn, ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/lib/stores/auth"
import { QueryBoundary } from "@/components/QueryBoundary"
import { showDialog } from "@/lib/stores/dialogs"
import { createdColumn } from "./columns"
import { ProjectNameCell } from "./ProjectNameCell"

const COLUMNS: ListColumn<ProjectResponse>[] = [
  {
    value: "description",
    label: "Description",
    className: "hidden md:table-cell",
    cellClassName: "max-w-62.5 truncate text-muted-foreground",
    cell: (p) => p.description || "–",
  },
  {
    value: "role",
    label: "Role",
    hint: "Your role on this project",
    className: "hidden lg:table-cell",
    cell: (p) => <Badge variant="outline">{ROLE_LABEL[p.effective_role]}</Badge>,
  },
  createdColumn(),
]

const projectRowMenu = (p: ProjectResponse) => (
  <DropdownMenu>
    <DropdownMenuTrigger
      render={<IconButton label="Project actions" size="icon" className="size-7" />}
    >
      <MoreHorizontal className="size-4" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem
        onClick={() => showDialog({ kind: "edit-project", projectId: p.id, tab: "members" })}
      >
        <Users className="size-4" />
        Members
      </DropdownMenuItem>
      <DropdownMenuItem onClick={() => showDialog({ kind: "download-history", projectId: p.id })}>
        <History className="size-4" />
        Download history
      </DropdownMenuItem>
      {canOwn(p.effective_role) && (
        <>
          <DropdownMenuItem
            onClick={() => showDialog({ kind: "edit-project", projectId: p.id, tab: "general" })}
          >
            <Pencil className="size-4" />
            Settings
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            variant="destructive"
            onClick={() => showDialog({ kind: "delete-project", projectId: p.id })}
          >
            <Trash2 className="size-4" />
            Delete
          </DropdownMenuItem>
        </>
      )}
    </DropdownMenuContent>
  </DropdownMenu>
)

/** The projects manager. A project is the container everything else lives in. */
export default function ProjectsListPage() {
  const { authEnabled, localFiles } = useAuth()
  // Without auth every project reads as owned, so roles are hidden.

  const navigate = useNavigate()
  const columns = authEnabled ? COLUMNS : COLUMNS.filter((c) => c.value !== "role")

  return (
    <ListShell
      description={
        authEnabled
          ? "Group networks, runs, reports and chats, and share them as one."
          : "Group networks, runs, reports and chats."
      }
      actions={
        <>
          {/* Only with local files is there a filesystem of the user's to adopt from. */}
          {localFiles && (
            <Button variant="outline" onClick={() => showDialog({ kind: "open-local" })}>
              <FolderOpen className="size-4" />
              Open project
            </Button>
          )}
          <Button onClick={() => navigate("/projects/new")}>
            <FolderPlus className="size-4" />
            New project
          </Button>
        </>
      }
    >
      <QueryBoundary>
        <ListPage
          storageKey="projects"
          query={projectsQuery}
          columns={columns}
          sort={{ by: "created_at" }}
          noun="project"
          searchPlaceholder="Search projects…"
          primary={{
            header: "Name",
            sortField: "name",
            // Takes the leftover width on a phone, so long names end in an ellipsis.
            className: "max-md:w-full max-md:max-w-0",
            cell: (p) => <ProjectNameCell project={p} showVisibility={authEnabled} />,
          }}
          rowKey={(p) => p.id}
          onRowClick={(p) => navigate(`/projects/${p.id}`)}
          rowMenu={projectRowMenu}
          empty={{ icon: Folder, title: "No projects" }}
          filteredEmpty="No projects match this filter."
        />
      </QueryBoundary>
    </ListShell>
  )
}
