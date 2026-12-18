/**
 * How an `opaqueInline` looks, picked from the kind of its `raw`. A footnote reference shows its
 * label as a superscript, every other kind its source as a mono chip. Text only, never HTML.
 */
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { cn } from "@/lib/utils"
import { footnoteLabel, inlineKind } from "./doc/opaque-inline"

export function OpaqueInlineView({ node, selected }: ReactNodeViewProps) {
  const raw = (node.attrs.raw ?? "") as string
  if (inlineKind(raw) === "footnoteRef") {
    return (
      <NodeViewWrapper
        as="sup"
        data-type="opaqueInline"
        contentEditable={false}
        className={cn(
          "rounded-sm border px-0.5 align-super text-xs leading-none text-muted-foreground",
          selected && "ring-1 ring-ring",
        )}
      >
        {footnoteLabel(raw)}
      </NodeViewWrapper>
    )
  }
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
