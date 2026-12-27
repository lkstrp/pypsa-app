/** The stock task list tokenizer, changed so an item's text may span several lines. */
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { TaskList } from "@tiptap/extension-list"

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

const stock = TaskList.config.markdownTokenizer!

export const taskListTokenizer: MarkdownTokenizer = {
  ...stock,
  tokenize(src, tokens, lexer) {
    const list = stock.tokenize(src, tokens, lexer)
    if (list) joinLines(list, (text) => lexer.inlineTokens(text))
    return list
  },
}
