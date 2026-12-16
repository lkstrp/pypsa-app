import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { fileImageSrc } from "@/lib/api/project-files"

/** A workdir image loads from the app's 307 address, any other `src` as written. */
export function ReportImageView({ node, extension }: ReactNodeViewProps) {
  const { projectId } = extension.options as { projectId?: string }
  const { src, alt, title } = node.attrs as {
    src: string
    alt?: string
    title?: string
  }
  return (
    <NodeViewWrapper data-drag-handle>
      <img src={fileImageSrc(src, projectId)} alt={alt ?? undefined} title={title ?? undefined} />
    </NodeViewWrapper>
  )
}
