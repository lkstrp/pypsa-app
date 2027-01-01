/** Fallback for any block the tokenizer cannot type, kept as one `raw` string, shown as a chip and written back verbatim. */
import { mergeAttributes, Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { Lexer } from "marked"
import { LEAF_LINE, LEAF_OPENER } from "@/lib/directive"
import { OpaqueBlockView } from "../OpaqueBlockView"
import { claimsTableLine, stripTrailingNewlines } from "./table-directive-node"
import { blockStart } from "./tokenizer-start"

export const OPAQUE_NAME = "opaqueBlock"

/** A line that ends a paragraph, so no lazy continuation: blank, ATX heading, list item, fence, blockquote, thematic break, HTML or display math. */
const INTERRUPT =
  /[ \t]*\n| {0,3}(?:#{1,6}(?:[ \t]|\n|$)|[-+*][ \t]|1[.)][ \t]|`{3}|~{3}|>|(?:[-*_][ \t]*){3,}(?:\n|$)|<|\$\$)/
    .source

const FOOTNOTE_DEF = new RegExp(
  `^\\[\\^[^\\]\\s]+\\]:[^\\n]*(?:\\n(?!${INTERRUPT})[^\\n]*)*` +
    `(?:\\n(?:[ \\t]*\\n)+(?: {4}|\\t)[^\\n]*(?:\\n(?!${INTERRUPT})[^\\n]*)*)*`,
)

const BLANK_REST = /[ \t]*(?:\n|$)/y

/** An HTML block may be indented by up to three spaces. */
const HTML_OPENER = / {0,3}</
const HTML_START = new RegExp(`^${HTML_OPENER.source}`)

/** The comment starting `src`, when nothing follows it on the line it closes on. */
function matchComment(src: string): string | undefined {
  const open = /^ {0,3}<!--/.exec(src)
  if (!open) return undefined
  const close = src.indexOf("-->", open[0].length)
  if (close === -1) return undefined
  BLANK_REST.lastIndex = close + 3
  return BLANK_REST.test(src) ? src.slice(0, BLANK_REST.lastIndex) : undefined
}

/** The opaque token for source `raw`, trailing newlines kept off the node's `raw` attr. */
export function opaqueToken(raw: string): MarkdownToken {
  return { type: OPAQUE_NAME, raw, attributes: { raw: stripTrailingNewlines(raw) } }
}

const opaqueBlockTokenizer: MarkdownTokenizer = {
  name: OPAQUE_NAME,
  level: "block",

  start: blockStart(new RegExp(`${LEAF_OPENER.source}|${HTML_OPENER.source}|\\[\\^[^\\]\\s]+\\]:`)),

  tokenize(src: string): MarkdownToken | undefined {
    const leaf = LEAF_LINE.exec(src)
    if (leaf) {
      const typed = leaf[1] === "chart" || claimsTableLine(leaf[0])
      return typed ? undefined : opaqueToken(leaf[0])
    }

    const footnote = FOOTNOTE_DEF.exec(src)
    if (footnote) return opaqueToken(footnote[0])

    if (!HTML_START.test(src)) return undefined
    const comment = matchComment(src)
    if (comment) return opaqueToken(comment)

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
      raw: {
        default: "",
        renderHTML: ({ raw }) => ({ "data-raw": raw }),
        parseHTML: (el) => el.getAttribute("data-raw") ?? "",
      },
      // Set on a whole body that failed to parse, which is saved byte for byte.
      wholeBody: { default: false, rendered: false },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${OPAQUE_NAME}"]` }]
  },

  renderHTML({ HTMLAttributes }) {
    return ["div", mergeAttributes(HTMLAttributes, { "data-type": OPAQUE_NAME })]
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
