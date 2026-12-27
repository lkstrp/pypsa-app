/** The stock list nodes, changed so the blocks of an item survive load, edit and save. */
import {
  InputRule,
  type JSONContent,
  type MarkdownRendererHelpers,
  type MarkdownToken,
} from "@tiptap/core"
import {
  getListMarker,
  ListItem,
  ORDERED_LIST_MARKER_PATTERN,
  OrderedList,
  TaskItem,
  TaskList,
} from "@tiptap/extension-list"
import type { ResolvedPos } from "@tiptap/pm/model"
import { orderedListTokenizer } from "./ordered-list-tokenizer"

/** Blocks that need no blank line between them, or below a paragraph. */
const TIGHT = new Set(["codeBlock", "heading", "bulletList", "orderedList", "taskList"])
const DIVIDER_LINE = /^(?:-[ \t]*){3,}$/

const LETTER_MARKER = new RegExp(`^(?!\\d)(${ORDERED_LIST_MARKER_PATTERN})([.)])(?=\\s)`, "gm")

const firstLine = (text: string) => text.split("\n", 1)[0]
const isEmptyParagraph = (node: JSONContent) => node.type === "paragraph" && !node.content?.length
/** A list the block lexer would not let end a paragraph. */
const isUnusualList = ({ type, attrs }: JSONContent) =>
  type === "orderedList" && Boolean(attrs?.type || (attrs?.start ?? 1) !== 1)

function fitsBelow(previous: JSONContent, next: JSONContent): boolean {
  if (isEmptyParagraph(previous) || isUnusualList(next)) return false
  if (previous.type === "paragraph") return TIGHT.has(next.type!) || next.type === "blockquote"
  return TIGHT.has(previous.type!) && (TIGHT.has(next.type!) || next.type === "blockquote")
}

/** Escapes lines of `text` that would load as a block, except a first letter marker with `keepLetter`. */
function escapeBlockOpeners(text: string, keepLetter: boolean): string {
  return text
    .replace(/^(\d+)([.)])(?=\s|$)/gm, "$1\\$2")
    .replace(/^(?=(?:#{1,6}|[-+])(?:\s|$)|(?:-{2,}|=+)[ \t]*$)/gm, "\\")
    .replace(LETTER_MARKER, (match, marker: string, end: string, offset: number) =>
      keepLetter && offset === 0 ? match : `${marker}\\${end}`,
    )
}

/** The blocks of `node` below each other, every line after the first indented by `indent` columns. */
function renderBlocks(node: JSONContent, h: MarkdownRendererHelpers, indent: number): string {
  const newline = `\n${" ".repeat(indent)}`
  let out = ""
  let previous: JSONContent | undefined
  node.content?.forEach((block, index) => {
    // The table serializer pads its output with newlines.
    let rendered = (h.renderChild?.(block, index) ?? h.renderChildren([block])).replace(
      /^\n+|\n+$/g,
      "",
    )
    if (block.type === "paragraph") {
      const keepLetter = index === 0 && node.content?.[1]?.type !== "orderedList"
      rendered = escapeBlockOpeners(rendered, keepLetter)
    }
    // A bare `-` right below text turns the text into a heading.
    const tight = previous && fitsBelow(previous, block) && !/^-[ \t]*$/.test(firstLine(rendered))
    if (previous) out += tight ? newline : `\n${newline}`
    // Blank lines are indented too, or the save collapses a run of them inside code.
    out += rendered.replaceAll("\n", newline)
    previous = block
  })
  return out
}

/** `tokens` with inline text as paragraphs. */
const asParagraphs = (tokens: MarkdownToken[]) =>
  tokens.map((token) => (token.type === "text" ? { ...token, type: "paragraph" } : token))

/** One item's tokens, with inline text as paragraphs. */
function readBlocks(tokens: MarkdownToken[]): MarkdownToken[] {
  const [first, ...rest] = tokens
  const [item, ...others] = first?.typeMarker ? (first.items ?? []) : []
  const [text, ...below] = item?.tokens ?? []
  // `- A. Smith` names someone, so a lone letter item is a list only on a line of its own.
  if (item && !others.length && (text?.type === "paragraph" || text?.type === "text")) {
    const marker = { type: "text", raw: item.marker as string, text: item.marker as string }
    const named = { ...text, tokens: [marker, ...(text.tokens ?? [])] }
    return readBlocks([named, ...below, ...rest])
  }
  return asParagraphs(tokens)
}

/** Whether `$pos` is in the block a bullet or numbered item starts with. */
const opensListItem = ($pos: ResolvedPos) =>
  $pos.depth > 1 && $pos.node(-1).type.name === "listItem" && $pos.index(-1) === 0

export const ReportListItem = ListItem.extend({
  // The parser yields items that start with a block, which the stock `paragraph block*` refuses on edit.
  content: "block+",

  addKeyboardShortcuts() {
    return {
      ...this.parent?.(),
      // Splitting the item would cut a code block in two, so the key is left to the code block.
      Enter: () =>
        !this.editor.state.selection.$from.parent.type.spec.code &&
        this.editor.commands.splitListItem(this.name),
    }
  },

  parseMarkdown(token, h) {
    const content = (h.parseBlockChildren ?? h.parseChildren)(readBlocks(token.tokens ?? []))
    return { type: "listItem", content: content.length ? content : [{ type: "paragraph" }] }
  },

  renderMarkdown(node, h, ctx) {
    const list = ctx.meta?.parentAttrs as { start?: number; type?: string } | undefined
    const marker =
      ctx.parentType === "orderedList"
        ? getListMarker(list?.type, (list?.start ?? 1) - 1 + ctx.index)
        : "- "
    // An empty line above a block does not load as a paragraph, and one above text ends the item.
    const [first, second] = node.content ?? []
    const skipFirst = second && isEmptyParagraph(first)
    const blocks = renderBlocks(node, h, marker.length)
    const body = skipFirst ? blocks.trimStart() : blocks
    const opening = skipFirst ? second : first
    const ownLine =
      (opening?.type === "orderedList" && opening.attrs?.type) ||
      DIVIDER_LINE.test(marker + firstLine(body))
    if (!ownLine) return marker + body
    // `marked` takes a dash with nothing but a space after it for text.
    return `${marker === "- " ? "-" : marker}\n${" ".repeat(marker.length)}${body}`
  },
})

export const ReportOrderedList = OrderedList.extend({
  markdownTokenizer: orderedListTokenizer,

  parseMarkdown(token, h) {
    if (!token.ordered) return []
    return {
      type: "orderedList",
      attrs: { start: token.start || 1, type: (token.typeMarker as string | undefined) ?? null },
      content: h.parseChildren(token.items ?? []),
    }
  },
})

export const ReportTaskItem = TaskItem.extend({
  addInputRules() {
    return (this.parent?.() ?? []).map(
      (rule) =>
        new InputRule({
          find: rule.find,
          undoable: rule.undoable,
          // `block+` lets the rule wrap the text in a task list inside the item.
          handler: (props) =>
            opensListItem(props.state.doc.resolve(props.range.from)) ? null : rule.handler(props),
        }),
    )
  },

  parseMarkdown(token, h) {
    return this.parent!({ ...token, nestedTokens: asParagraphs(token.nestedTokens ?? []) }, h)
  },

  renderMarkdown: (node, h) => `- [${node.attrs?.checked ? "x" : " "}] ${renderBlocks(node, h, 2)}`,
})

export const ReportTaskList = TaskList.extend({
  addCommands() {
    return {
      toggleTaskList:
        () =>
        ({ state, chain, commands }) => {
          const { $from, $to } = state.selection
          const range = $from.blockRange($to)
          const opensItem = range?.parent.type.name === "listItem" && range.startIndex === 0
          // `block+` lets the task list be wrapped inside the item, so lift the text out of it first.
          return opensItem
            ? chain().clearNodes().toggleList(this.name, this.options.itemTypeName).run()
            : commands.toggleList(this.name, this.options.itemTypeName)
        },
    }
  },
})
