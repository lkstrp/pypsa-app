/**
 * The report image node: a relative `src` such as `figures/x.png` names a file in the
 * report's project workdir and renders from the workdir route. Only the DOM gets the
 * resolved URL, the node's `src` attr (and so the markdown) keeps the path as written.
 */
import { Image, type ImageOptions } from "@tiptap/extension-image"
import { mergeAttributes } from "@tiptap/core"
import { workdirImageSrc } from "@/lib/api/workdir-download"

export const ReportImage = Image.extend<ImageOptions & { projectId?: string }>({
  addOptions() {
    return { ...(this.parent?.() as ImageOptions), projectId: undefined }
  },
  renderHTML({ HTMLAttributes }) {
    const attrs = mergeAttributes(this.options.HTMLAttributes, HTMLAttributes)
    if (typeof attrs.src === "string") {
      attrs.src = workdirImageSrc(attrs.src, this.options.projectId)
    }
    return ["img", attrs]
  },
})
