/**
 * The stock code block plus a `fence` attr, so `~~~` and longer fences serialize back as written.
 * A block whose own text would close its fence is saved with a longer one.
 */
import { CodeBlock } from "@tiptap/extension-code-block"

const DEFAULT_FENCE = "```"
/** Backticks and tildes mixed, since the editor's parser lets such a run close a fence too. */
const CLOSING_LINE = /^ {0,3}([`~]{3,})[ \t]*$/gm

/** `fence`, or one character more than the longest line of `body` that would close it. */
function fenceFor(body: string, fence: string): string {
  const closing = [...body.matchAll(CLOSING_LINE)]
    .map((match) => match[1])
    .filter((marker) => marker.startsWith(fence))
  if (!closing.length) return fence
  return fence[0].repeat(Math.max(...closing.map((marker) => marker.length)) + 1)
}

export const ReportCodeBlock = CodeBlock.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      fence: { default: DEFAULT_FENCE, rendered: false },
    }
  },

  parseMarkdown: (token, helpers) => {
    const raw = token.raw ?? ""
    const fenced = raw.startsWith("```") || raw.startsWith("~~~")
    if (!fenced && token.codeBlockStyle !== "indented") {
      return []
    }
    const fence = fenced ? (/^(`+|~+)/.exec(raw)?.[0] ?? DEFAULT_FENCE) : DEFAULT_FENCE
    return helpers.createNode(
      "codeBlock",
      { language: token.lang || null, fence },
      token.text ? [helpers.createTextNode(token.text)] : [],
    )
  },

  renderMarkdown: (node, h) => {
    const language = node.attrs?.language || ""
    const body = node.content ? h.renderChildren(node.content) : ""
    const fence = fenceFor(body, node.attrs?.fence || DEFAULT_FENCE)
    return [`${fence}${language}`, body, fence].join("\n")
  },
})
