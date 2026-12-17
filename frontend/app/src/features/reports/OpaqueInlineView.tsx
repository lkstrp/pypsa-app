/** The chip an `opaqueInline` renders as: its raw source as text, never as HTML. */
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { cn } from "@/lib/utils"

export function OpaqueInlineView({ node, selected }: ReactNodeViewProps) {
  const raw = (node.attrs.raw ?? "") as string
  return (
    <NodeViewWrapper
      as="span"
      data-type="opaqueInline"
      contentEditable={false}
      className={cn(
        "box-decoration-clone rounded-md border bg-muted px-1 font-mono text-xs text-muted-foreground",
        selected && "ring-1 ring-ring",
      )}
    >
      {raw}
    </NodeViewWrapper>
  )
}
