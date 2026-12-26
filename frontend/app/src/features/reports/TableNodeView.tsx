/** The `tableDirective` view, the cited table under its document's name, over its caption. */
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { Skeleton } from "@/components/ui/skeleton"
import { MissingFigure } from "@/features/charts"
import { TableView } from "@/features/tables"
import { missingReason, useDocumentAt } from "@/lib/api/queries"
import { parseLeafLine } from "@/lib/directive"
import { cn } from "@/lib/utils"
import type { TableDirectiveOptions } from "./doc/table-directive-node"

export function TableNodeView({
  node,
  editor,
  extension,
  deleteNode,
  selected,
}: ReactNodeViewProps) {
  const { projectId } = extension.options as TableDirectiveOptions
  const { address = "", caption } = parseLeafLine(node.attrs.raw as string)?.attrs ?? {}
  const cited = useDocumentAt(projectId ?? "", address)
  const { data } = cited
  const missing = missingReason(cited.error)

  if (missing) {
    return (
      <NodeViewWrapper data-type="tableDirective">
        <MissingFigure
          noun="table"
          reason={missing}
          onRemove={editor.isEditable ? deleteNode : undefined}
        />
      </NodeViewWrapper>
    )
  }

  const doc = data?.kind === "table" ? data : undefined
  const failure = !projectId
    ? "This table has no project."
    : data
      ? doc
        ? null
        : "This address does not name a table."
      : cited.error?.message
  const shownCaption = caption ?? doc?.body.caption

  return (
    <NodeViewWrapper
      data-type="tableDirective"
      contentEditable={false}
      className={cn("my-3 rounded-md", selected && editor.isEditable && "ring-1 ring-ring")}
    >
      {doc && <div className="text-sm font-medium text-foreground">{doc.name}</div>}
      {failure ? (
        <div role="alert" className="text-sm text-destructive">
          {failure}
        </div>
      ) : doc ? (
        <div className="my-1 flex max-h-96 flex-col print:max-h-none">
          <TableView projectId={projectId!} definition={doc.body.definition} />
        </div>
      ) : (
        <Skeleton className="h-60 w-full" />
      )}
      {shownCaption && (
        <div className="mt-1.5 text-caption text-muted-foreground">{shownCaption}</div>
      )}
    </NodeViewWrapper>
  )
}
