/**
 * Task items whose text spans several lines, which the library saves without the indent its own
 * parser needs to keep them in the item.
 */
import type { MarkdownToken } from "@tiptap/core"
import { TaskItem, TaskList } from "@tiptap/extension-list"

// The parser cuts this many characters off each later line of an item.
const HANG = "  "

/** Indents the later lines. Four or more spaces, or a tab, would read as a code block. */
function hang(markdown: string): string {
  const [first, ...rest] = markdown.split("\n")
  const indented = rest.map((line) =>
    line.trim() === "" ? "" : HANG + line.replace(/^(?: {4}| {0,3}\t)[ \t]*/, "   "),
  )
  return [first, ...indented].join("\n")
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

const tokenizer = TaskList.config.markdownTokenizer!

export const ReportTaskList = TaskList.extend({
  markdownTokenizer: {
    ...tokenizer,
    tokenize(src, tokens, lexer) {
      const list = tokenizer.tokenize(src, tokens, lexer)
      if (list) joinLines(list, (text) => lexer.inlineTokens(text))
      return list
    },
  },
})

export const ReportTaskItem = TaskItem.extend({
  renderMarkdown(node, h, ctx) {
    const renderChildren: typeof h.renderChildren = (nodes, separator) => {
      const markdown = h.renderChildren(nodes, separator)
      const isText = Array.isArray(nodes) && nodes[0] === node.content?.[0]
      return isText ? hang(markdown) : markdown
    }
    return this.parent?.(node, { ...h, renderChildren }, ctx) ?? ""
  },
})
