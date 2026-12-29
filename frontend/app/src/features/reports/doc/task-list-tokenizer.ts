/**
 * A task list reader with the stock token shape, reading line by line where the stock one splits
 * the whole rest of the source at every block.
 */
import type { MarkdownLexerConfiguration, MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { blockScope } from "./report-marked"
import { lineAt, neverStarts } from "./tokenizer-start"

const ITEM = /^(\s*)([-+*])\s+\[([ xX])\]\s+(?!\s)(.*)$/

const indentOf = (line: string) => /^\s*/.exec(line)![0].length

/** The first line from `start` on that is not blank, past the end of `src` if there is none. */
function nextText(src: string, start: number): { at: number; line: string } {
  let at = start
  while (at <= src.length) {
    const line = lineAt(src, at)
    if (line.trim()) return { at, line }
    at += line.length + 1
  }
  return { at, line: "" }
}

/** `nextText(src, 0)`, looked up once for blank lines that marked reads block by block. */
function firstText(src: string): { at: number; line: string } {
  const scope = blockScope()
  if (scope?.textAhead !== undefined && src.length >= scope.textAhead) {
    const at = src.length - scope.textAhead
    return { at, line: lineAt(src, at) }
  }
  const next = nextText(src, 0)
  if (scope) scope.textAhead = src.length - next.at
  return next
}

function readTaskList(
  src: string,
  lexer: MarkdownLexerConfiguration,
  first = nextText(src, 0),
): { items: MarkdownToken[]; raw: string } | undefined {
  let { at, line } = first
  let match = ITEM.exec(line)
  if (!match) return undefined

  const items: MarkdownToken[] = []
  // Kept across blank lines, so that a run of them is looked through once.
  let ahead = { at: -1, indent: 0 }
  while (match) {
    const [, space, , mark, content] = match
    const nested: string[] = []
    for (at += line.length + 1; at <= src.length; at += line.length + 1) {
      line = lineAt(src, at)
      if (line.trim()) {
        if (indentOf(line) <= space.length) break
      } else {
        if (ahead.at < at) {
          const next = nextText(src, at)
          ahead = { at: next.at, indent: indentOf(next.line) }
        }
        // A blank line stays with the item only if an indented line follows.
        if (ahead.indent <= space.length) break
      }
      nested.push(line)
    }

    const dedented = nested.map((nestedLine) => nestedLine.slice(space.length + 2)).join("\n")
    const nestedTokens = dedented.trim() ? readNested(dedented, lexer) : undefined
    items.push({
      type: "taskItem",
      raw: "",
      mainContent: content,
      indentLevel: space.length,
      checked: mark !== " ",
      text: content,
      tokens: lexer.inlineTokens(content),
      nestedTokens,
    })

    line = at <= src.length ? lineAt(src, at) : ""
    match = ITEM.exec(line)
  }
  return { items, raw: at > src.length ? `${src}\n` : src.slice(0, at) }
}

/** An item's indented lines, a task list first if they start with one. */
function readNested(src: string, lexer: MarkdownLexerConfiguration): MarkdownToken[] {
  const list = readTaskList(src, lexer)
  if (!list) return lexer.blockTokens(src)
  const rest = src.slice(list.raw.length)
  const taskList = { type: "taskList", ...list }
  return rest.trim() ? [taskList, ...lexer.blockTokens(rest)] : [taskList]
}

/** Moves the lines right below an item's first one back into its text, nested lists included. */
function joinLines(list: MarkdownToken, inlineTokens: (src: string) => MarkdownToken[]): void {
  for (const item of (list.items ?? []) as MarkdownToken[]) {
    const nested = (item.nestedTokens ?? []) as MarkdownToken[]
    // After a blank line the first token is a `space`, and the text stays its own paragraph.
    if (nested[0]?.type === "paragraph" || nested[0]?.type === "text") {
      item.text = `${item.text}\n${nested[0].text}`
      item.tokens = inlineTokens(item.text)
      nested.shift()
    }
    for (const token of nested) if (token.type === "taskList") joinLines(token, inlineTokens)
  }
}

export const taskListTokenizer: MarkdownTokenizer = {
  name: "taskList",
  level: "block",
  // marked ends a paragraph before a list itself.
  start: neverStarts,
  tokenize(src, _tokens, lexer) {
    const list = readTaskList(src, lexer, firstText(src))
    if (!list) return undefined
    const token = { type: "taskList", ...list }
    joinLines(token, (text) => lexer.inlineTokens(text))
    return token
  },
}
