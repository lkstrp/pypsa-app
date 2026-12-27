/** Renders a `table` chat part, the version its address pins, at a limited height. */
import { useContext, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { Bookmark, FileSpreadsheet } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Skeleton } from "@/components/ui/skeleton"
import {
  CHART_PILL_HOVER_REVEAL_CLASSES,
  CHART_PILL_ROOT_CLASSES,
  downloadCsv,
  MissingFigure,
} from "@/features/charts"
import { TableView } from "@/features/tables"
import {
  documentKeys,
  missingReason,
  useDocumentAt,
  useKeepDocument,
  useProject,
} from "@/lib/api/queries"
import type { TableDefinition, TablePart, TableRenderResponse } from "@/lib/api/types"
import { canEdit } from "@/lib/roles"
import { cn } from "@/lib/utils"
import { AddToReportMenu } from "./AddToReportMenu"
import { AdjustInChat } from "./AdjustInChat"
import { CARD_ACTIONS_CLASSES, CardTitle } from "./CardTitle"
import { ChatProjectContext } from "./chat-project"
import { OpenAsTab } from "./OpenAsTab"

export function ChatTable({ part }: { part: TablePart }) {
  const projectId = useContext(ChatProjectContext)
  const qc = useQueryClient()
  const unpinned = part.address.replace(/@\d+$/, "")
  const pinned = useDocumentAt(part.project_id, part.address)
  const current = useDocumentAt(part.project_id, unpinned)
  const { data: project } = useProject(part.project_id)
  const keep = useKeepDocument(part.project_id)
  // Tagged with its definition, so the CSV is never another definition's rows.
  const [drawn, setDrawn] = useState<{
    definition: TableDefinition
    data: TableRenderResponse
  } | null>(null)

  const missing = missingReason(pinned.error ?? current.error)
  if (missing) return <MissingFigure noun="table" reason={missing} onRemove={undefined} />

  const doc = pinned.data?.kind === "table" ? pinned.data : undefined
  const definition = doc?.body.definition
  const data = drawn && drawn.definition === definition ? drawn.data : null
  const version = doc?.version.number
  const newest = current.data?.version.number
  const cited =
    version == null || newest == null ? null : version < newest ? part.address : unpinned
  const title = part.title || "table"
  const listed = current.data?.listed
  const documentId = current.data?.id

  return (
    <div className="group/chart relative w-full">
      <CardTitle title={part.title} kept={listed}>
        <div
          role="toolbar"
          aria-label="Table actions"
          className={cn(
            CHART_PILL_ROOT_CLASSES,
            CHART_PILL_HOVER_REVEAL_CLASSES,
            CARD_ACTIONS_CLASSES,
          )}
        >
          <OpenAsTab projectId={part.project_id} address={part.address} />
          {projectId && (
            <AdjustInChat
              variant="icon"
              projectId={projectId}
              target={{ kind: "table", address: part.address, title }}
            />
          )}
          <IconButton
            label="Download CSV"
            type="button"
            disabled={!data}
            onClick={() =>
              data &&
              downloadCsv({ columns: data.columns.map((c) => c.name), rows: data.rows }, title)
            }
          >
            <FileSpreadsheet className="size-3.5" />
          </IconButton>
          {listed === false && documentId && project && canEdit(project.effective_role) && (
            <IconButton
              label="Keep table"
              type="button"
              disabled={keep.isPending}
              onClick={() => keep.mutate(documentId)}
            >
              <Bookmark className="size-3.5" />
            </IconButton>
          )}
          {projectId && cited && (
            <AddToReportMenu
              projectId={projectId}
              address={cited}
              onAdded={() =>
                void qc.invalidateQueries({
                  queryKey: documentKeys.detail(documentId),
                  exact: true,
                })
              }
            />
          )}
        </div>
      </CardTitle>
      {definition ? (
        <div className="flex max-h-80 flex-col">
          <TableView
            projectId={part.project_id}
            definition={definition}
            onData={(next) => setDrawn(next && { definition, data: next })}
          />
        </div>
      ) : pinned.error ? (
        <div role="alert" className="text-sm text-destructive">
          {pinned.error.message}
        </div>
      ) : (
        <Skeleton className="h-60 w-full" />
      )}
    </div>
  )
}
