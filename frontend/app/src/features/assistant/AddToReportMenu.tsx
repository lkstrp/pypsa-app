/**
 * The Add to report menu, which adds a chart or table as the citation of its `address` and anything else as
 * the markdown `block`.
 */
import { useState, type ComponentProps } from "react"
import { useNavigate } from "react-router"
import { useQueryClient } from "@tanstack/react-query"
import { FilePlus2, FileText } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  useAppendToReport,
  createProjectReport,
  showApiError,
  toast,
  useProject,
  useProjectContents,
} from "@/lib/api/queries"
import type { ProjectReportRef } from "@/lib/api/types"
import { citeDirective } from "@/features/charts"
import { tableDirective } from "@/lib/directive"
import { canEdit } from "@/lib/roles"
import { focusedReportId, openReportIds, tabHref } from "@/workspace"

/** Focused report tab, then open report tabs in tab order, then the rest newest first. */
function orderReports(reports: ProjectReportRef[], projectId: string): ProjectReportRef[] {
  const byId = new Map(reports.map((r) => [r.id, r]))
  const ordered: ProjectReportRef[] = []
  const take = (id: string) => {
    const report = byId.get(id)
    if (!report) return
    byId.delete(id)
    ordered.push(report)
  }
  const focused = focusedReportId(projectId)
  if (focused) take(focused)
  for (const id of openReportIds(projectId)) take(id)
  const rest = [...byId.values()].sort((a, b) => b.updated_at.localeCompare(a.updated_at))
  return [...ordered, ...rest]
}

/** Mounted only while the menu is open, so the tab order is read fresh each time. */
function ReportItems({
  projectId,
  reports,
  onPick,
  onNew,
}: {
  projectId: string
  reports: ProjectReportRef[]
  onPick: (reportId: string) => void
  onNew: () => void
}) {
  return (
    <>
      {orderReports(reports, projectId).map((r) => (
        <DropdownMenuItem key={r.id} onClick={() => onPick(r.id)}>
          <FileText />
          <span className="min-w-0 truncate">{r.name}</span>
        </DropdownMenuItem>
      ))}
      {reports.length > 0 && <DropdownMenuSeparator />}
      <DropdownMenuItem onClick={onNew}>
        <FilePlus2 />
        Create report…
      </DropdownMenuItem>
    </>
  )
}

type Addition = { address: string; block?: never } | { block: string; address?: never }

export function AddToReportMenu({
  projectId,
  address,
  block,
  size,
  variant,
  onAdded,
}: Addition & {
  projectId: string
  /** Called once the report holds the addition. */
  onAdded?: () => void
  size?: ComponentProps<typeof IconButton>["size"]
  variant?: ComponentProps<typeof IconButton>["variant"]
}) {
  const { data: project } = useProject(projectId)
  const { data: contents } = useProjectContents(projectId)
  const qc = useQueryClient()
  const navigate = useNavigate()
  const append = useAppendToReport(projectId)
  const [creating, setCreating] = useState(false)
  if (!project || !canEdit(project.effective_role)) return null

  const add = (reportId: string) =>
    append.mutate(
      {
        reportId,
        markdown:
          address === undefined
            ? block
            : address.startsWith("table:")
              ? tableDirective(address)
              : citeDirective(address),
        cites: address,
      },
      {
        onSuccess: ({ report, appended }) => {
          onAdded?.()
          toast.success(`${appended ? "Added to" : "Already in"} ${report.name}`, {
            action: {
              label: "Open",
              onClick: () =>
                navigate(
                  tabHref({
                    kind: "report",
                    reportId: report.id,
                    projectId: report.project_id,
                  }),
                ),
            },
          })
        },
        onError: showApiError,
      },
    )

  const addToNew = async () => {
    setCreating(true)
    try {
      const report = await createProjectReport(qc, projectId)
      if (report) add(report.id)
    } finally {
      setCreating(false)
    }
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <IconButton
            label="Add to report"
            type="button"
            size={size}
            variant={variant}
            disabled={append.isPending || creating}
          />
        }
      >
        <FilePlus2 className="size-3.5" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <ReportItems
          projectId={projectId}
          reports={contents?.reports ?? []}
          onPick={add}
          onNew={() => void addToNew()}
        />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
