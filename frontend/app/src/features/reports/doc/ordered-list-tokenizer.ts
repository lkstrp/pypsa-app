/** Reads a numbered, lettered or roman list, each item dedented to its content and lexed as blocks. */
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import {
  detectMarkerType,
  markerToStart,
  ORDERED_LIST_MARKER_PATTERN,
  OrderedList,
} from "@tiptap/extension-list"

const TAB_STOP = 4
const MARKER = new RegExp(`^([ \\t]*)(${ORDERED_LIST_MARKER_PATTERN})[.)](?:([ \\t]+)(.*)|$)`)
/** One list marker at the start of a line, which can hold several, as in `1. - a`. */
const CONTAINER = new RegExp(`^[ \\t]*(?:[-+*]|(?:${ORDERED_LIST_MARKER_PATTERN})[.)])[ \\t]+`)
const FENCE = /^[ \t]*(`{3,}(?!.*`)|~{3,})/
const DIVIDER = /(?:(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|(?:\*[ \t]*){3,})$/.source
/** An unindented line that starts a block of its own, so it does not continue an item's paragraph. */
const INTERRUPT = new RegExp(`^(?:#{1,6}(?:\\s|$)|[-+*]\\s|\`{3}|~{3}|\\$\\$|>|\\||::|${DIVIDER})`)
/** An item line that is no paragraph text, so an unindented line below it does not continue it. */
const NOT_A_PARAGRAPH = new RegExp(`^(?:#{1,6}\\s|\\||\\$\\$|::|${DIVIDER})`)

interface Item {
  marker: string
  raw: string[]
  lines: string[]
  /** Columns to strip from the lines below the marker, fewer once a block is indented less. */
  strip: number
  fence?: { run: string; indent: number }
  /** Still in the paragraph on the marker line. */
  inFirstParagraph: boolean
  /** Whether an unindented line would continue the last one. */
  acceptsLazy: boolean
}

/** The column `space` ends at when it starts at `column`. */
function advance(space: string, column = 0): number {
  for (const char of space) column += char === "\t" ? TAB_STOP - (column % TAB_STOP) : 1
  return column
}

const indentOf = (line: string) => advance(/^[ \t]*/.exec(line)![0])

/** `line` without its first `columns` columns of indentation, later tabs kept. */
function dedent(line: string, columns: number): string {
  let column = 0
  let index = 0
  while (column < columns && (line[index] === " " || line[index] === "\t")) {
    column = advance(line[index++], column)
  }
  return " ".repeat(Math.max(column - columns, 0)) + line.slice(index)
}

function readMarker(line: string) {
  const match = MARKER.exec(line)
  if (!match) return undefined
  const [, space, marker, gap, content = ""] = match
  const numeric = /^\d/.test(marker)
  // A bare `a.` ends a sentence more often than it starts a list, and `Dr.` has no marker type.
  if (!numeric && (gap === undefined || !detectMarkerType(marker))) return undefined
  const indent = advance(space)
  const end = indent + marker.length + 1
  return { indent, marker, numeric, content, column: content ? advance(gap, end) : end + 1 }
}

/** Adds one dedented line to `item`, tracking whether a fence is open. */
function addLine(item: Item, line: string) {
  const { fence } = item
  if (fence) {
    const text = line.trim()
    const closes =
      text.startsWith(fence.run) && !/[^`~]/.test(text) && indentOf(line) - fence.indent < TAB_STOP
    if (closes) item.fence = undefined
    item.lines.push(line)
    return
  }

  let text = line
  for (let marker = CONTAINER.exec(text); marker; marker = CONTAINER.exec(text)) {
    text = text.slice(marker[0].length)
  }
  const run = FENCE.exec(text)?.[1]
  if (run) item.fence = { run, indent: line.length - text.trimStart().length }
  text = text.trimStart()

  // The block lexer would read some lists right below text as more text, or a bare `-` as a heading underline.
  const startsList = readMarker(line) || /^[ \t]*[-+*][ \t]*$/.test(line)
  if (item.inFirstParagraph && item.lines.length > 0 && startsList) {
    item.lines.push("")
    item.inFirstParagraph = false
  }
  const isEmpty = /^[-+*]?$/.test(text)
  if (isEmpty || run || /^(?:\$\$|<)/.test(text)) item.inFirstParagraph = false
  item.acceptsLazy = !isEmpty && !run && !NOT_A_PARAGRAPH.test(text)
  item.lines.push(line)
}

/** The items of the list `lines` starts with, and how many lines they take. */
function readItems(lines: string[]): { items: Item[]; consumed: number } {
  const first = readMarker(lines[0])
  const items: Item[] = []
  let consumed = 0
  if (!first) return { items, consumed }

  for (; consumed < lines.length; consumed++) {
    const line = lines[consumed]
    const item = items.at(-1)
    const indent = indentOf(line)

    if (item && !line.trim()) {
      addLine(item, dedent(line, item.strip))
    } else if (item && indent > first.indent) {
      const opensBlock = item.fence || CONTAINER.test(line) || FENCE.test(line)
      if (opensBlock) item.strip = Math.min(item.strip, indent)
      addLine(item, dedent(line, item.strip))
    } else {
      const marker = readMarker(line)
      if (marker?.numeric === first.numeric) {
        const next: Item = {
          marker: marker.marker,
          raw: [],
          lines: [],
          strip: marker.column,
          inFirstParagraph: true,
          acceptsLazy: false,
        }
        addLine(next, marker.content)
        items.push(next)
      } else if (!marker && item?.acceptsLazy && !item.fence && !INTERRUPT.test(line.trimStart())) {
        addLine(item, line.trimStart())
      } else {
        break
      }
    }
    items.at(-1)!.raw.push(line)
  }
  return { items, consumed }
}

export const orderedListTokenizer: MarkdownTokenizer = {
  ...(OrderedList.config.markdownTokenizer as MarkdownTokenizer),

  tokenize(src, _tokens, lexer) {
    // Every block start comes through here, so splitting the whole source first would be slow.
    if (!readMarker(src.split("\n", 1)[0])) return undefined
    const lines = src.split("\n")
    const { items, consumed } = readItems(lines)
    return {
      type: "list",
      ordered: true,
      start: markerToStart(items[0].marker),
      typeMarker: detectMarkerType(items[0].marker),
      raw: lines.slice(0, consumed).join("\n"),
      items: items.map<MarkdownToken>((item) => ({
        type: "list_item",
        raw: item.raw.join("\n"),
        marker: `${item.raw[0].trimStart().slice(0, item.marker.length + 1)} `,
        tokens: lexer.blockTokens(item.lines.join("\n").trimEnd()),
      })),
    }
  },
}
