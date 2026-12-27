/**
 * The report image node: a relative `src` such as `figures/x.png` names a file in the
 * report's project workdir. The live view loads it from a batch-minted file-host link
 * (`ReportImageView`), and `renderHTML` is the 307 route for a view-less render. Only the DOM gets
 * the resolved URL, the node's `src` attr (and so the markdown) keeps the path as written.
 */
import { Image, type ImageOptions } from "@tiptap/extension-image"
import { mergeAttributes } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { fileImageSrc } from "@/lib/api/project-files"
import { ReportImageView } from "../ReportImageView"
import { markdownDestination } from "./destination"

export const ReportImage = Image.extend<ImageOptions & { projectId?: string }>({
  addOptions() {
    return { ...(this.parent?.() as ImageOptions), projectId: undefined }
  },
  addNodeView() {
    return ReactNodeViewRenderer(ReportImageView)
  },
  renderHTML({ HTMLAttributes }) {
    const attrs = mergeAttributes(this.options.HTMLAttributes, HTMLAttributes)
    if (typeof attrs.src === "string") {
      attrs.src = fileImageSrc(attrs.src, this.options.projectId)
    }
    return ["img", attrs]
  },
  renderMarkdown: (node) =>
    `![${node.attrs?.alt ?? ""}]` +
    markdownDestination(node.attrs?.src ?? "", node.attrs?.title ?? ""),
})
