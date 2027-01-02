/** The `chartDirective` view, a cited or inline chart in a `ChartFrame` with the pill's Edit-directive popover. */
import { useCallback, useMemo, useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import type { ECharts } from "@/components/chart"
import {
  ChartFrame,
  ChartGate,
  ChartPill,
  ChartView,
  definitionFromAttrs,
  directiveProblem,
  FileState,
  isOlderPin,
  MissingFigure,
  WIDTH_CLASSES,
  type WidthClass,
} from "@/features/charts"
import { AdjustInChat } from "@/features/assistant"
import {
  fileState,
  isConverting,
  missingReason,
  useNewestVersion,
  useResolvedChart,
} from "@/lib/api/queries"
import type { ChartRenderResponse } from "@/lib/api/types"
import {
  chartAttrsFromLine,
  chartLine,
  chartLineAttrs,
  chartNodeAttrs,
  type ChartDirectiveOptions,
} from "./doc/chart-node"
import { ROW_NAME } from "./doc/row-node"

type ChartAttrs = Record<string, string | null | undefined>

export function ChartNodeView({
  node,
  editor,
  extension,
  getPos,
  updateAttributes,
  deleteNode,
  selected,
}: ReactNodeViewProps) {
  const attrs = node.attrs as ChartAttrs
  const { projectId, getReportId } = extension.options as ChartDirectiveOptions
  const {
    address,
    source,
    form,
    networks,
    files,
    query,
    facet,
    fold,
    marks,
    style,
    echarts,
    title,
    subtitle,
    caption,
    credit,
    width: rawWidth,
  } = attrs
  const { definition: inline, frame } = useMemo(
    () =>
      definitionFromAttrs({
        source,
        form,
        networks,
        files,
        query,
        facet,
        fold,
        marks,
        style,
        echarts,
        title,
        subtitle,
        caption,
        credit,
        width: rawWidth,
      }),
    [
      source,
      form,
      networks,
      files,
      query,
      facet,
      fold,
      marks,
      style,
      echarts,
      title,
      subtitle,
      caption,
      credit,
      rawWidth,
    ],
  )
  const citing = address != null
  // Each lookup is a request of its own, so it waits for the pane with the render.
  const [near, setNear] = useState(false)
  const openLookup = useCallback(() => setNear(true), [])
  const resolved = useResolvedChart(projectId ?? "", address ?? "", near)
  const newest = useNewestVersion(projectId ?? "", address ?? "", near)
  // A refusal cached from an earlier visit is asked again behind the gate, not shown in its place.
  const refusal = near ? resolved.error : null
  const cited = citing ? resolved.data : undefined
  const missing = citing ? missingReason(refusal) : null
  const definition = citing ? (cited?.definition ?? null) : inline
  const [chart, setChart] = useState<ECharts | null>(null)
  const [payload, setPayload] = useState<ChartRenderResponse | null>(null)

  // A bare chart at the top level always reads the column's full width, whatever
  // stray attr it kept from being moved out of a row.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass)
      ? (attrs.width as WidthClass)
      : "full"

  // From the raw attrs, so a query's JSON text (`1.0`) is shown as the author wrote it.
  const directive = chartLine(chartLineAttrs(node.attrs))

  const editDirective = (text: string) => {
    const parsed = chartAttrsFromLine(text)
    if (!parsed) return "not a ::chart{...} directive"
    const problem = directiveProblem(parsed)
    if (problem) return problem
    updateAttributes(chartNodeAttrs(parsed))
    return null
  }

  const networkNames = payload?.networks.map((n) => n.name).join(", ")
  const pillTitle = frame.title ?? cited?.title ?? payload?.title ?? "chart"
  const reportId = getReportId?.()
  const line = reportId && attrs.id ? `report:${reportId}#charts/${attrs.id}` : null
  const incomplete = directiveProblem(attrs) ?? (projectId ? null : "no project")
  const waiting =
    !incomplete && citing && !cited && isConverting(refusal) ? fileState(refusal) : null
  const failure = incomplete
    ? `This chart's definition is incomplete: ${incomplete}`
    : citing && !cited
      ? refusal?.message
      : null

  if (missing) {
    return (
      <NodeViewWrapper data-type="chartDirective" data-width={inRow ? width : undefined}>
        <MissingFigure reason={missing} onRemove={editor.isEditable ? deleteNode : undefined} />
      </NodeViewWrapper>
    )
  }

  return (
    <NodeViewWrapper data-type="chartDirective" data-width={inRow ? width : undefined}>
      <div className="relative">
        {selected && editor.isEditable && (
          <ChartPill
            inRow={inRow}
            widthValue={width}
            onWidth={(w) => updateAttributes({ width: w })}
            actions={{
              chart,
              payload,
              title: pillTitle,
              extra:
                projectId && line ? (
                  <AdjustInChat
                    variant="icon"
                    projectId={projectId}
                    target={{
                      address: line,
                      place: line,
                      title: pillTitle,
                      older: isOlderPin(cited, newest),
                    }}
                  />
                ) : undefined,
              edit: { onDelete: deleteNode, directive, onEditDirective: editDirective },
            }}
          />
        )}
        <ChartFrame
          frame={frame}
          defaults={{
            title: cited?.title || payload?.title || null,
            caption: cited?.caption,
            credit: payload?.credit || networkNames || null,
          }}
          selected={selected}
          editable={editor.isEditable}
          onFrameChange={(patch) => updateAttributes(patch)}
        >
          {waiting ? (
            <FileState state={waiting} height={160} />
          ) : !failure ? (
            <ChartGate keep={reportId && `${reportId}:${directive}`} onOpen={openLookup}>
              <ChartView
                projectId={projectId}
                definition={definition}
                onChart={(c, res) => {
                  setChart(c)
                  setPayload(res)
                }}
              />
            </ChartGate>
          ) : (
            <div
              role="alert"
              className="flex h-40 items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive"
            >
              {failure}
            </div>
          )}
        </ChartFrame>
      </div>
    </NodeViewWrapper>
  )
}
