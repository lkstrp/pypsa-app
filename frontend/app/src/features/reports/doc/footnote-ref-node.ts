/** `[^label]`, an inline atom for a footnote reference. */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { backspaceDeletesAtom } from "./inline-atom"

export const FOOTNOTE_REF_NAME = "footnoteRef"

const FOOTNOTE_REF = /^\[\^([^\]\s]+)\]/

export const footnoteRefTokenizer: MarkdownTokenizer = {
  name: FOOTNOTE_REF_NAME,
  level: "inline",

  start(src: string) {
    return src.indexOf("[^")
  },

  tokenize(src: string): MarkdownToken | undefined {
    const match = FOOTNOTE_REF.exec(src)
    return match
      ? { type: FOOTNOTE_REF_NAME, raw: match[0], attributes: { raw: match[0] } }
      : undefined
  },
}

export const FootnoteRefNode = Node.create({
  name: FOOTNOTE_REF_NAME,
  inline: true,
  group: "inline",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return { raw: { default: "" } }
  },

  parseHTML() {
    return [
      {
        tag: `sup[data-type="${FOOTNOTE_REF_NAME}"]`,
        // The chip's HTML carries only the label, so rebuild the source from it.
        getAttrs: (el) => ({ raw: `[^${(el as HTMLElement).textContent ?? ""}]` }),
      },
    ]
  },

  renderHTML({ node }) {
    const raw = String(node.attrs.raw ?? "")
    const label = FOOTNOTE_REF.exec(raw)?.[1] ?? raw
    return ["sup", { "data-type": FOOTNOTE_REF_NAME, class: "report-footnote-ref" }, label]
  },

  addKeyboardShortcuts() {
    return {
      Backspace: () => backspaceDeletesAtom(this.editor, FOOTNOTE_REF_NAME),
    }
  },

  markdownTokenName: FOOTNOTE_REF_NAME,
  markdownTokenizer: footnoteRefTokenizer,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(FOOTNOTE_REF_NAME, {
      raw: (token.attributes?.raw ?? token.raw ?? "") as string,
    }),

  renderMarkdown: (node) => String((node.attrs as { raw?: string } | undefined)?.raw ?? ""),
})
