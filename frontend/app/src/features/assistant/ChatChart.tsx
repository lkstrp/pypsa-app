/**
 * Renders a `chart` chat part, the version its address pins, read-only with a view-only `ChartPill`.
 */
import { useContext, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { Bookmark, Check, Copy } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import type { ECharts } from "@/components/chart"
import {
  CHART_PILL_HOVER_REVEAL_CLASSES,
  ChartPill,
  ChartView,
  citeDirective,
  FileState,
  isOlderPin,
  MissingFigure,
} from "@/features/charts"
import {
  fileState,
  isConverting,
  markListed,
  missingReason,
  useKeepDocument,
  useProject,
  useNewestVersion,
  useResolvedChart,
} from "@/lib/api/queries"
import type { ChartPart, ChartRenderResponse } from "@/lib/api/types"
import { canEdit } from "@/lib/roles"
import { useCopied } from "@/lib/use-copied"
import { cn } from "@/lib/utils"
import { AddToReportMenu } from "./AddToReportMenu"
import { AdjustInChat } from "./AdjustInChat"
import { CARD_ACTIONS_CLASSES, CardTitle } from "./CardTitle"
import { ChatProjectContext } from "./chat-project"
import { OpenAsTab } from "./OpenAsTab"

export function ChatChart({ part }: { part: ChartPart }) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [payload, setPayload] = useState<ChartRenderResponse | null>(null)
  const { copied, copy } = useCopied()
  const projectId = useContext(ChatProjectContext)
  const qc = useQueryClient()
  const resolved = useResolvedChart(part.project_id, part.address)
  const { data: project } = useProject(part.project_id)
  const keep = useKeepDocument(part.project_id)

  const unpinned = part.address.replace(/@\d+$/, "")
  const newest = useNewestVersion(part.project_id, part.address)
  const version = resolved.data?.version
  const cited =
    version == null || newest == null ? null : version < newest ? part.address : unpinned
  const title = part.title || "chart"
  const documentId = resolved.data?.document_id
  const unlisted = resolved.data?.listed === false

  const waiting = !resolved.data && isConverting(resolved.error) ? fileState(resolved.error) : null
  const missing = missingReason(resolved.error)
  if (missing) return <MissingFigure reason={missing} onRemove={undefined} />

  return (
    <div className="group/chart relative w-full">
      <CardTitle title={part.title} kept={resolved.data?.listed}>
        <ChartPill
          inRow={false}
          widthValue="full"
          onWidth={() => {}}
          actions={{
            chart,
            payload,
            title,
            lead: (
              <>
                <OpenAsTab projectId={part.project_id} address={part.address} />
                {projectId && (
                  <AdjustInChat
                    variant="icon"
                    projectId={projectId}
                    target={{
                      address: part.address,
                      place: part.address,
                      title,
                      older: isOlderPin(resolved.data, newest),
                    }}
                  />
                )}
              </>
            ),
            extra: (
              <>
                {cited && (
                  <IconButton
                    label={copied ? "Copied" : "Copy directive"}
                    type="button"
                    onClick={() => void copy(citeDirective(cited), null)}
                  >
                    {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
                  </IconButton>
                )}
                {unlisted && documentId && project && canEdit(project.effective_role) && (
                  <IconButton
                    label="Keep chart"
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
                    onAdded={() => documentId && markListed(qc, documentId)}
                  />
                )}
              </>
            ),
          }}
          className={cn(CHART_PILL_HOVER_REVEAL_CLASSES, CARD_ACTIONS_CLASSES)}
        />
      </CardTitle>
      {waiting ? (
        <FileState state={waiting} height={160} />
      ) : resolved.error && !resolved.data ? (
        <div role="alert" className="text-sm text-destructive">
          {resolved.error.message}
        </div>
      ) : (
        <ChartView
          projectId={part.project_id}
          definition={resolved.data?.definition ?? null}
          onChart={(c, res) => {
            setChart(c)
            setPayload(res)
          }}
        />
      )}
    </div>
  )
}
