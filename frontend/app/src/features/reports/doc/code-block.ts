/**
 * The stock code block plus a `fence` attr, so `~~~` and longer fences serialize back as written.
 * A block whose own text would close its fence is saved with a longer one.
 */
import type { Attributes } from "@tiptap/core"
import { CodeBlock } from "@tiptap/extension-code-block"

// Not `data-language`, which web pages set on their own code blocks.
const INFO_ATTR = "data-report-language"

const DEFAULT_FENCE = "```"
const FENCE = /^(?:`{3,}|~{3,})$/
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
    const stock: Attributes = this.parent?.() ?? {}
    return {
      ...stock,
      language: {
        ...stock.language,
        rendered: true,
        // The stock class name ends at the first space, so it cannot carry `{python} echo=false`.
        renderHTML: ({ language }) => (/\s/.test(language ?? "") ? { [INFO_ATTR]: language } : {}),
        parseHTML: (el) => el.getAttribute(INFO_ATTR) ?? stock.language?.parseHTML?.(el),
      },
      fence: {
        default: DEFAULT_FENCE,
        renderHTML: ({ fence }) => (fence === DEFAULT_FENCE ? {} : { "data-fence": fence }),
        parseHTML: (el) => FENCE.exec(el.getAttribute("data-fence") ?? "")?.[0] ?? DEFAULT_FENCE,
      },
    }
  },

  parseMarkdown: (token, helpers) => {
    // A fence may be indented by up to three spaces.
    const opening = /^ {0,3}(`{3,}|~{3,})/.exec(token.raw ?? "")
    if (!opening && token.codeBlockStyle !== "indented") {
      return []
    }
    const fence = opening?.[1] ?? DEFAULT_FENCE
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
