/**
 * The report image node: a relative `src` such as `figures/x.png` names a file in the
 * report's project workdir. The live view loads it from a batch-minted file-host link
 * (`ReportImageView`), and `renderHTML` is the 307 route for a view-less render. Only the DOM gets
 * the resolved URL, the node's `src` attr (and so the markdown) keeps the path as written, and
 * a copy carries it in `data-report-src`.
 */
import { Image, type ImageOptions } from "@tiptap/extension-image"
import { mergeAttributes } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { fileImageSrc } from "@/lib/api/project-files"
import { ReportImageView } from "../ReportImageView"
import { markdownDestination } from "./destination"

// Not `data-src`, which web pages use for lazy loading.
const PATH_ATTR = "data-report-src"

export const ReportImage = Image.extend<ImageOptions & { projectId?: string }>({
  addOptions() {
    return { ...(this.parent?.() as ImageOptions), projectId: undefined }
  },
  addAttributes() {
    return {
      ...this.parent?.(),
      src: {
        default: null,
        parseHTML: (el) => el.getAttribute(PATH_ATTR) ?? el.getAttribute("src"),
      },
      // The default parser turns a title such as "1.50" into a number.
      alt: { default: null, parseHTML: (el) => el.getAttribute("alt") },
      title: { default: null, parseHTML: (el) => el.getAttribute("title") },
    }
  },
  parseHTML() {
    // The stock rule refuses every `data:` image, and one copied from a report carries the attribute.
    return [{ tag: `img[${PATH_ATTR}]` }, ...(this.parent?.() ?? [])]
  },
  addNodeView() {
    return ReactNodeViewRenderer(ReportImageView)
  },
  renderHTML({ HTMLAttributes }) {
    const attrs = mergeAttributes(this.options.HTMLAttributes, HTMLAttributes)
    if (typeof attrs.src === "string") {
      const written = attrs.src
      attrs.src = fileImageSrc(written, this.options.projectId)
      if (attrs.src !== written || written.startsWith("data:")) attrs[PATH_ATTR] = written
    }
    return ["img", attrs]
  },
  renderMarkdown: (node) =>
    `![${node.attrs?.alt ?? ""}]` +
    markdownDestination(node.attrs?.src ?? "", node.attrs?.title ?? ""),
})
