/** `::table{address=... caption=...}`, an atom leaf node holding its line, written back as it was read. */
import { mergeAttributes, Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { Plugin } from "@tiptap/pm/state"
import type { Node as ProseNode } from "@tiptap/pm/model"
import { LEAF_LINE, LEAF_OPENER, parseLeafLine } from "@/lib/directive"
import { TableNodeView } from "../TableNodeView"
import { inRowSource, ROW_NAME } from "./row-node"
import { blockStart } from "./tokenizer-start"

export interface TableDirectiveOptions {
  /** The project the table renders against. */
  projectId?: string
}

export const TABLE_NAME = "tableDirective"

const TABLE_ADDRESS = /^table:[^@#]+(?:@[1-9]\d*)?$/

/** Whether `line` is the table node's, naming a table outside a row. */
export function claimsTableLine(line: string): boolean {
  const parsed = parseLeafLine(line)
  return (
    parsed?.name === "table" && TABLE_ADDRESS.test(parsed.attrs.address ?? "") && !inRowSource()
  )
}

/** `raw` without its trailing newlines, in one pass where `/\n+$/` rescans each inner run. */
export function stripTrailingNewlines(raw: string): string {
  let end = raw.length
  while (raw[end - 1] === "\n") end -= 1
  return raw.slice(0, end)
}

/** Block tokenizer for the `::table` lines it claims, the rest being the opaque block's. */
const tableTokenizer: MarkdownTokenizer = {
  name: TABLE_NAME,
  level: "block",

  start: blockStart(LEAF_OPENER),

  tokenize(src: string): MarkdownToken | undefined {
    const match = LEAF_LINE.exec(src)
    if (!match || !claimsTableLine(match[0])) return undefined
    return { type: TABLE_NAME, raw: match[0], attributes: { raw: stripTrailingNewlines(match[0]) } }
  },
}

function hasTableInRow(doc: ProseNode): boolean {
  let found = false
  doc.descendants((node) => {
    if (node.type.name !== ROW_NAME) return !found
    node.descendants((child) => {
      found ||= child.type.name === TABLE_NAME
      return !found
    })
    return false
  })
  return found
}

export const TableDirective = Node.create<TableDirectiveOptions>({
  name: TABLE_NAME,
  group: "block",
  atom: true,
  content: "",
  selectable: true,

  addOptions() {
    return { projectId: undefined }
  },

  addAttributes() {
    return { raw: { default: "" } }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${TABLE_NAME}"]` }]
  },

  renderHTML({ HTMLAttributes }) {
    return ["div", mergeAttributes({ "data-type": TABLE_NAME }, HTMLAttributes)]
  },

  addNodeView() {
    return ReactNodeViewRenderer(TableNodeView)
  },

  // Rows lay out charts by width, so a drag or paste must not put a table in one.
  addProseMirrorPlugins() {
    return [new Plugin({ filterTransaction: (tr) => !tr.docChanged || !hasTableInRow(tr.doc) })]
  },

  markdownTokenName: TABLE_NAME,
  markdownTokenizer: tableTokenizer,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(TABLE_NAME, { raw: (token.attributes?.raw ?? "") as string }),

  renderMarkdown: (node) => (node.attrs?.raw ?? "") as string,
})
