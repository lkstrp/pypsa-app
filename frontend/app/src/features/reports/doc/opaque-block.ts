/** Fallback for any block the tokenizer cannot type, kept as one `raw` string, shown as a chip and written back verbatim. */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { Lexer } from "marked"
import { LEAF_LINE } from "@/lib/directive"
import { OpaqueBlockView } from "../OpaqueBlockView"

export const OPAQUE_NAME = "opaqueBlock"

/** A `$$` line, a body with no blank line, and the next `$$` line. An unclosed `$$` does not match. */
const DISPLAY_MATH = /^\$\$[ \t]*\n(?![ \t]*\n)(?:(?!\n[ \t]*\n)[\s\S])*?\n\$\$[ \t]*(?:\n|$)/

/** A line that ends a paragraph, so no lazy continuation: blank, ATX heading, list item, fence, blockquote, thematic break, HTML or display math. */
const INTERRUPT =
  /[ \t]*\n| {0,3}(?:#{1,6}(?:[ \t]|\n|$)|[-+*][ \t]|1[.)][ \t]|`{3}|~{3}|>|(?:[-*_][ \t]*){3,}(?:\n|$)|<|\$\$)/
    .source

const FOOTNOTE_DEF = new RegExp(
  `^\\[\\^[^\\]\\s]+\\]:[^\\n]*(?:\\n(?!${INTERRUPT})[^\\n]*)*` +
    `(?:\\n(?:[ \\t]*\\n)+(?: {4}|\\t)[^\\n]*(?:\\n(?!${INTERRUPT})[^\\n]*)*)*`,
)

const HTML_COMMENT = /^<!--[\s\S]*?-->[ \t]*(?:\n|$)/

/** The opaque token for source `raw`, trailing newlines kept off the node's `raw` attr. */
export function opaqueToken(raw: string): MarkdownToken {
  return { type: OPAQUE_NAME, raw, attributes: { raw: raw.replace(/\n+$/, "") } }
}

export const opaqueBlockTokenizer: MarkdownTokenizer = {
  name: OPAQUE_NAME,
  level: "block",

  start(src: string) {
    // marked already passes `src.slice(1)`, so a line start is a match after a newline.
    const match = /(?<=\n)(?:::[A-Za-z]|<|\$\$|\[\^[^\]\s]+\]:)/.exec(src)
    return match ? match.index : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const leaf = LEAF_LINE.exec(src)
    if (leaf) return leaf[1] === "chart" ? undefined : opaqueToken(leaf[0])

    if (src.startsWith("$$")) {
      const math = DISPLAY_MATH.exec(src)
      return math ? opaqueToken(math[0]) : undefined
    }

    const footnote = FOOTNOTE_DEF.exec(src)
    if (footnote) return opaqueToken(footnote[0])

    if (!src.startsWith("<")) return undefined
    const comment = HTML_COMMENT.exec(src)
    if (comment) return opaqueToken(comment[0])

    const html = Lexer.rules.block.gfm.html.exec(src)
    return html ? opaqueToken(html[0]) : undefined
  },
}

export const OpaqueBlock = Node.create({
  name: OPAQUE_NAME,
  group: "block",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return {
      raw: { default: "" },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${OPAQUE_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": OPAQUE_NAME }]
  },

  addNodeView() {
    return ReactNodeViewRenderer(OpaqueBlockView)
  },

  markdownTokenName: OPAQUE_NAME,
  markdownTokenizer: opaqueBlockTokenizer,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(OPAQUE_NAME, { raw: (token.attributes?.raw ?? "") as string }),

  renderMarkdown: (node) => (node.attrs?.raw ?? "") as string,
})
