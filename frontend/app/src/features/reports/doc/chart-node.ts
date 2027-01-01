/**
 * `::chart{...}`, an atom leaf node carrying a whole inline chart definition plus frame attrs,
 * with `chartAttrsFromLine` and `chartLine` as its line parser and serializer.
 */
import { Node, PasteRule } from "@tiptap/core"
import type { Editor } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { CHART_ATTRS } from "@/features/charts"
import {
  LEAF_LINE,
  LEAF_OPENER,
  chartLineIndexes,
  formatLeafLine,
  parseAttrs,
  parseLeafLine,
} from "@/lib/directive"
import { ChartNodeView } from "../ChartNodeView"
import { OPAQUE_NAME } from "./opaque-block"
import { ROW_NAME } from "./row-node"
import { blockStart } from "./tokenizer-start"

export interface ChartDirectiveOptions {
  /** The project the chart renders against; the node view reads it. */
  projectId?: string
  /** Reads the report's id for Adjust in chat, set only on the editable mount. */
  getReportId?: () => string | undefined
}

export const CHART_NAME = "chartDirective"

const NAMED_ATTRS: readonly string[] = CHART_ATTRS

/** The attrs of one `::chart{...}` line, null for anything else. */
export function chartAttrsFromLine(text: string): Record<string, string> | null {
  const parsed = parseLeafLine(text)
  return parsed?.name === "chart" ? parsed.attrs : null
}

/** One directive line from its attrs; a bare `::chart` when there are none. */
export function chartLine(attrs: Record<string, string>): string {
  return formatLeafLine("chart", attrs)
}

/**
 * A line's attrs as the node's: the named ones by key (null when absent), every other attr kept in `params`.
 */
export function chartNodeAttrs(attrs: Record<string, string>): Record<string, unknown> {
  const params: Record<string, string> = {}
  const node: Record<string, unknown> = Object.fromEntries(NAMED_ATTRS.map((key) => [key, null]))
  for (const [key, value] of Object.entries(attrs)) {
    if (NAMED_ATTRS.includes(key)) node[key] = value
    else params[key] = value
  }
  node.params = params
  return node
}

/** The node's attrs flattened back to a line's: the named ones present, then `params`. */
export function chartLineAttrs(attrs: Record<string, unknown>): Record<string, string> {
  const flat: Record<string, string> = {}
  for (const key of NAMED_ATTRS) {
    const value = attrs[key]
    if (value !== null && value !== undefined) flat[key] = String(value)
  }
  const params = (attrs.params ?? {}) as Record<string, string>
  for (const [key, value] of Object.entries(params)) flat[key] = value
  return flat
}

/**
 * Takes over the chart lines a save rewrote, keeping nodes edited since `sent`.
 * `saved` may differ from `sent` in chart lines only, as they pair up by number.
 */
export function adoptChartLines(editor: Editor, sent: string, saved: string): void {
  const before = sent.split("\n")
  const after = saved.split("\n")
  // Sent line to the saved lines it became, in document order.
  const became = new Map<string, string[]>()
  for (const i of chartLineIndexes(before)) {
    became.set(before[i], [...(became.get(before[i]) ?? []), after[i]])
  }

  const { tr } = editor.state
  tr.doc.descendants((node, pos, parent) => {
    if (node.type.name === OPAQUE_NAME) {
      // Opaque chart lines stay as they are, but still take their turn.
      const raw = String(node.attrs.raw ?? "").split("\n")
      for (const i of chartLineIndexes(raw)) became.get(raw[i])?.shift()
    }
    // A chart inside a quote or a list is no `::chart` line to the backend.
    const inPlace = parent?.type.name === "doc" || parent?.type.name === ROW_NAME
    if (node.type.name !== CHART_NAME || !inPlace) return true
    const line = chartLine(chartLineAttrs(node.attrs))
    const next = became.get(line)?.shift()
    const attrs = next === undefined || next === line ? null : chartAttrsFromLine(next)
    if (!attrs) return false
    for (const [key, value] of Object.entries(chartNodeAttrs(attrs))) {
      // An attr step moves no positions, so `pos` holds for the nodes still to come.
      if (JSON.stringify(value) !== JSON.stringify(node.attrs[key])) {
        tr.setNodeAttribute(pos, key, value)
      }
    }
    return false
  })
  if (tr.docChanged) {
    editor.view.dispatch(tr.setMeta("addToHistory", false).setMeta("preventUpdate", true))
  }
}

// A whole pasted `::chart{...}` line.
const PASTE_CHART = /^::chart\{.*\}$/

/** Block tokenizer for `::chart{...}` lines; every other `::name` line is the opaque block's. */
const chartTokenizer: MarkdownTokenizer = {
  name: CHART_NAME,
  level: "block",

  start: blockStart(LEAF_OPENER),

  tokenize(src: string): MarkdownToken | undefined {
    const match = LEAF_LINE.exec(src)
    if (!match || match[1] !== "chart") return undefined
    return { type: CHART_NAME, raw: match[0], attributes: parseAttrs(match[2] ?? "") }
  },
}

export const ChartDirective = Node.create<ChartDirectiveOptions>({
  name: CHART_NAME,
  group: "block",
  atom: true,
  content: "",
  selectable: true,

  addOptions() {
    return { projectId: undefined }
  },

  addAttributes() {
    return {
      ...Object.fromEntries(NAMED_ATTRS.map((key) => [key, { default: null, rendered: false }])),
      params: { default: {}, rendered: false },
    }
  },

  parseHTML() {
    return [
      {
        tag: `div[data-type="${CHART_NAME}"]`,
        getAttrs: (el) => {
          const attrs = chartAttrsFromLine(el.getAttribute("data-line") ?? "")
          return attrs && chartNodeAttrs(attrs)
        },
      },
    ]
  },

  // The whole line in one attribute, so that a new chart attr survives a paste too.
  renderHTML({ node }) {
    return ["div", { "data-type": CHART_NAME, "data-line": chartLine(chartLineAttrs(node.attrs)) }]
  },

  addNodeView() {
    return ReactNodeViewRenderer(ChartNodeView, { trackNodeViewPosition: true })
  },

  // A plain-text paste skips the markdown path and lands in a paragraph, so reparse it here.
  addPasteRules() {
    return [
      new PasteRule({
        find: (text: string) => {
          const match = PASTE_CHART.exec(text)
          return match ? [{ index: match.index, text: match[0] }] : null
        },
        handler: ({ state, chain, range, match }) => {
          // `find` only sees the pasted substring, so require it to span the whole text block.
          const $from = state.doc.resolve(range.from)
          if (range.from !== $from.start() || range.to !== $from.end()) return null

          const parsed = this.editor.markdown?.parse(match[0])
          const node = parsed?.content?.[0]
          if (!node) return null
          chain().deleteRange(range).insertContentAt(range.from, node)
          return undefined
        },
      }),
    ]
  },

  markdownTokenName: CHART_NAME,
  markdownTokenizer: chartTokenizer,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(
      CHART_NAME,
      chartNodeAttrs((token.attributes ?? {}) as Record<string, string>),
      [],
    ),

  renderMarkdown: (node) =>
    chartLine(chartLineAttrs((node.attrs ?? {}) as Record<string, unknown>)),
})
