/**
 * The `==text==` highlight mark, stricter than the official tokenizer so `a == b == c` stays text.
 */
import Highlight from "@tiptap/extension-highlight"
import { OPAQUE_INLINE_NAME, STRICT_HIGHLIGHT } from "./opaque-inline"
import { inlineStart } from "./tokenizer-start"

export const ReportHighlight = Highlight.extend({
  // The serializer opens a mark only on text, so a highlight holding an inline atom would not round-trip.
  parseMarkdown: (token, helpers) => {
    const content = helpers.parseInline(token.tokens ?? [])
    if (content.some((node) => node.type !== "text")) {
      return helpers.createNode(OPAQUE_INLINE_NAME, { raw: token.raw })
    }
    return helpers.applyMark("highlight", content)
  },

  markdownTokenizer: {
    name: "highlight",
    level: "inline",
    start: inlineStart(/==/),
    tokenize(src, _tokens, helpers) {
      const match = STRICT_HIGHLIGHT.exec(src)
      if (!match) return undefined
      const text = match[1]
      return { type: "highlight", raw: match[0], text, tokens: helpers.inlineTokens(text) }
    },
  },
})
