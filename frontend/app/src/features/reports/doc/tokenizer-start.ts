/**
 * The `start` hooks of the report tokenizers, each answering with the first opener of any of them
 * so that none scans past another's.
 */
import { Lexer } from "marked"
import { containerCloses, type SourceScope } from "@/lib/directive"
import { blockScope } from "./report-marked"

/** How far ahead an inline opener is looked for, so that each inline step costs a bounded scan. */
export const INLINE_WINDOW = 512
/** Longer than any inline opener, so one across the window edge is still found. */
const SLACK = 16

const { html: HTML, paragraph: PARAGRAPH } = Lexer.rules.block.gfm
/** A line that may be a table's delimiter row, which ends a paragraph at the line before it. */
const DELIMITER_ROW = /^ {0,3}(?=[^\n]*-)[|:-][-:| \t]*$/
const LAST_WHITESPACE = /\s+(?=\S*$)/
/** The ASCII characters at the end of the window, which a web or email address may continue. */
const LAST_ADDRESS = /(?<![!-~])[!-~]+$/

/** The line of `src` that begins at `start`, without its newline. */
export function lineAt(src: string, start: number): string {
  const end = src.indexOf("\n", start)
  return src.slice(start, end === -1 ? src.length : end)
}

/** The declared openers of one level, combined into one pattern per flag set. */
function openers(extraFlags: string) {
  const sources = new Map<string, Set<string>>()
  let combined: RegExp[] | undefined
  let last: { src: string; at: number } | undefined
  return {
    add({ source, flags }: RegExp) {
      sources.set(flags, (sources.get(flags) ?? new Set()).add(source))
      combined = undefined
      last = undefined
    },
    patterns: () =>
      (combined ??= [...sources].map(
        ([flags, set]) => new RegExp([...set].join("|"), flags + extraFlags),
      )),
    remember(src: string, find: () => number): number {
      if (last?.src !== src) last = { src, at: find() }
      return last.at
    },
  }
}

const block = openers("y")
const inline = openers("")

/**
 * Whether a tokenizer takes the block an opener starts. marked would join a paragraph cut at any
 * other line back together, copying it each time.
 */
function isClaimed(src: string, scope: SourceScope): boolean {
  if (src.startsWith(":::")) return containerCloses(src, scope)
  if (!/^ {0,3}</.test(src)) return true
  // An indented tag such as `<br>` cannot end a paragraph.
  const line = lineAt(src, 0).trimStart()
  if (src.startsWith(" ") && PARAGRAPH.exec(`x\n${line}\n`)?.[0] !== "x") return false
  return HTML.test(src)
}

/**
 * Whether a chart or container indented by two spaces starts the block marked cut to `src`, one
 * character in. Any other leaf directive is text there.
 */
function opensIndentedDirective(src: string): boolean {
  if (!/^ ::(?:chart\b|:[A-Za-z])/.test(src)) return false
  const scope = blockScope()
  if (scope?.source[scope.source.length - src.length - 1] !== " ") return false
  const opens = block.patterns().some((pattern) => {
    pattern.lastIndex = 1
    return pattern.test(src)
  })
  return opens && isClaimed(src.slice(1), scope)
}

/** The first line after the first one that opens a block, unless the paragraph ends before it. */
function findBlock(src: string): number {
  const scope = blockScope() ?? { source: src }
  const patterns = block.patterns()
  let start = src.indexOf("\n") + 1
  while (start > 0) {
    const opens = patterns.some((pattern) => {
      pattern.lastIndex = start
      return pattern.test(src)
    })
    if (opens && isClaimed(src.slice(start), scope)) return start
    const line = lineAt(src, start)
    const end = start + line.length
    let probe = `x\n${line}\n`
    if (end < src.length) {
      // marked ends a paragraph here even if the cell counts then make no table.
      const next = lineAt(src, end + 1)
      if (DELIMITER_ROW.test(next)) probe += `${next}\n`
    }
    if (PARAGRAPH.exec(probe)?.[0] === "x") return -1
    start = end < src.length ? end + 1 : 0
  }
  return -1
}

/** The first opener in the window, else where the text can be cut without splitting a word. */
function findInline(src: string): number {
  const head = src.slice(0, INLINE_WINDOW + SLACK)
  let first = -1
  for (const pattern of inline.patterns()) {
    const at = head.search(pattern)
    if (at !== -1 && (first === -1 || at < first)) first = at
  }
  if (first !== -1 || src.length <= INLINE_WINDOW) return first
  // A run at the very start would cut one character off it at a time.
  const window = src.slice(0, INLINE_WINDOW)
  return LAST_WHITESPACE.exec(window)?.index || LAST_ADDRESS.exec(window)?.index || INLINE_WINDOW
}

/** The `start` of a block tokenizer, `opener` matching at the start of a line. */
export function blockStart(opener: RegExp) {
  block.add(opener)
  return function (this: { lexer: { state: { top: boolean } } } | void, src: string): number {
    // marked only cuts a top-level paragraph, anywhere else the answer is dropped.
    if (this && !this.lexer.state.top) return -1
    // Not remembered, as the answer also depends on the character before `src`.
    if (opensIndentedDirective(src)) return 1
    return block.remember(src, () => findBlock(src))
  }
}

/** The `start` of an inline tokenizer, `opener` matching anywhere. */
export function inlineStart(opener: RegExp) {
  inline.add(opener)
  return (src: string): number => inline.remember(src, () => findInline(src))
}

/** The `start` of a tokenizer that must not cut what comes before it. */
export const neverStarts = (): number => -1
