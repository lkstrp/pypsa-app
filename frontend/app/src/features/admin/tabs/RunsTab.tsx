import { Play, Trash2 } from "lucide-react"
import { useNavigate } from "react-router"
import type { ListColumn } from "@/components/list-controls"
import { ListPage, type FacetDef } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import { showDialog } from "@/lib/stores/dialogs"
import type { RunStatus, RunSummary } from "@/lib/api/types"
import { adminRunsQuery, useAdminBackends } from "@/lib/api/queries"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import { RunStatusBadge } from "@/components/run-status"
import { createdColumn } from "@/features/projects"
import { formatMoney } from "@/lib/format"
import { tabHref } from "@/workspace"

const RUN_COLUMNS: ListColumn<RunSummary>[] = [
  {
    value: "status",
    label: "Status",
    cell: (r) => <RunStatusBadge status={r.status} cancelling={r.cancelling} />,
  },
  { value: "backend", label: "Backend", cellClassName: "font-mono", cell: (r) => r.backend.name },
  {
    value: "cost",
    label: "Cost",
    className: "hidden lg:table-cell",
    numeric: true,
    sortField: "cost",
    cell: (r) => (r.cost.amount > 0 ? formatMoney(r.cost.amount, r.cost.currency) : "–"),
  },
  createdColumn(),
]

const STATUS_OPTIONS = (Object.entries(RUN_STATUS_LABEL) as [RunStatus, string][]).map(
  ([value, label]) => ({
    value,
    label,
  }),
)

export function RunsTab() {
  const navigate = useNavigate()
  const { data: backends } = useAdminBackends()
  const facets: FacetDef<"status" | "backend">[] = [
    { name: "status", title: "Status", options: STATUS_OPTIONS },
    {
      name: "backend",
      title: "Backend",
      options: (backends ?? []).map((b) => ({ value: b.name, label: b.name })),
    },
  ]

  return (
    <ListPage
      storageKey="admin:runs"
      query={adminRunsQuery}
      columns={RUN_COLUMNS}
      sort={{ by: "created_at" }}
      facets={facets}
      noun="run"
      searchPlaceholder="Search runs…"
      primary={{
        header: "Workflow",
        sortField: "workflow",
        cell: (r) => (
          <button
            className="max-w-72 truncate font-mono font-medium hover:underline"
            onClick={() => navigate(tabHref({ kind: "run", runId: r.id, projectId: r.project_id }))}
          >
            {r.workflow}
          </button>
        ),
      }}
      rowKey={(r) => r.id}
      onRowClick={(r) => navigate(tabHref({ kind: "run", runId: r.id, projectId: r.project_id }))}
      rowMenu={(r) => (
        <IconButton
          label="Delete run"
          variant="muted"
          size="icon"
          className="size-7"
          onClick={() =>
            showDialog({ kind: "delete-run", id: r.id, label: r.workflow, admin: true })
          }
        >
          <Trash2 className="size-3.5" />
        </IconButton>
      )}
      empty={{ icon: Play, title: "No runs on this server." }}
      filteredEmpty="No runs match this filter."
      toolbarWhenEmpty
    />
  )
}
