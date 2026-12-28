/** One figure on a board: title, gist, origin line, an Adjust slot and the chart with its pill. */
import { Info } from "lucide-react"
import { useState, type ReactNode } from "react"
import type { ECharts } from "@/components/chart"
import { CHART_PILL_HOVER_REVEAL_CLASSES, ChartGate, ChartPill, ChartView } from "@/features/charts"
import type { BoardFigure as Figure, ChartRenderResponse } from "@/lib/api/types"
import { IconButton } from "@/components/icon-button"
import { Surface } from "@/components/ui/surface"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { DocumentHistory } from "@/features/documents"
import { canEdit } from "@/lib/roles"

/** A figure the board draws by default says nothing about where it came from. */
const ORIGIN_LABEL: Partial<Record<Figure["origin"], string>> = {
  asked: "Asked for in chat",
  adjusted: "Adjusted in chat",
  added: "Added to the map",
}

export function BoardFigure({
  projectId,
  version,
  figure,
  ringed,
  adjust,
  extra,
  onFullscreen,
  onRemove,
}: {
  projectId: string
  version: string
  figure: Figure
  ringed: boolean
  /** Where the Adjust button goes. */
  adjust?: ReactNode
  /** Fills the pill's extra slot once the chart has rendered. */
  extra?: ReactNode
  /** Called when the figure opens full screen. */
  onFullscreen?: () => void
  /** Absent for a viewer: the pill then has no Delete. */
  onRemove?: () => void
}) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [payload, setPayload] = useState<ChartRenderResponse | null>(null)
  const [about, setAbout] = useState(false)
  const doc = figure.document

  return (
    <Surface
      variant="round"
      render={<section />}
      id={`board-${figure.entry_id}`}
      data-ringed={ringed || undefined}
      className="scroll-mt-4 p-2"
    >
      <header className="mb-2 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-sm font-medium text-foreground">{figure.title}</h3>
          {figure.gist && <p className="text-sm text-muted-foreground">{figure.gist}</p>}
          {ORIGIN_LABEL[figure.origin] && (
            <p className="text-xs text-muted-foreground">{ORIGIN_LABEL[figure.origin]}</p>
          )}
        </div>
        {adjust}
      </header>
      <div className="group/chart relative w-full">
        <ChartPill
          inRow={false}
          widthValue="full"
          onWidth={() => {}}
          onFullscreen={onFullscreen}
          actions={{
            chart,
            payload,
            title: figure.title,
            extra: (
              <>
                {doc && (
                  <IconButton
                    label="About this figure"
                    variant="ghost"
                    size="icon-sm"
                    shape="pill"
                    onClick={() => setAbout(true)}
                  >
                    <Info />
                  </IconButton>
                )}
                {payload && extra}
              </>
            ),
            edit: onRemove && { onDelete: onRemove },
          }}
          className={CHART_PILL_HOVER_REVEAL_CLASSES}
        />
        <ChartGate>
          <ChartView
            projectId={projectId}
            definition={figure.definition}
            version={version}
            onChart={(c, res) => {
              setChart(c)
              setPayload(res)
            }}
          />
        </ChartGate>
      </div>
      {doc && (
        <Dialog open={about} onOpenChange={setAbout}>
          <DialogContent className="max-h-viewport-85 overflow-y-auto">
            <DialogHeader>
              <DialogTitle>About this figure</DialogTitle>
              <DialogDescription>{figure.title}</DialogDescription>
            </DialogHeader>
            <DocumentHistory
              projectId={doc.project_id}
              documentId={doc.id}
              canRestore={canEdit(doc.effective_role)}
              onOriginOpened={() => setAbout(false)}
            />
          </DialogContent>
        </Dialog>
      )}
    </Surface>
  )
}
