/**
 * Inline counterpart of `OpaqueBlock`: a span the editor has no typed node for, kept as one
 * `raw` string, shown as a chip and written back verbatim. `INLINE_CLAIMS` is the single list
 * of what it claims, so a new inline syntax only has to add a function there.
 */
import { mergeAttributes, Node } from "@tiptap/core"
import type { Mark } from "@tiptap/core"
import { Lexer } from "marked"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { backspaceDeletesAtom } from "./inline-atom"
import { OpaqueInlineView } from "../OpaqueInlineView"

export const OPAQUE_INLINE_NAME = "opaqueInline"

/** Returns the raw prefix of `src` it claims, or undefined. */
export type InlineClaim = (src: string) => string | undefined

// Pandoc's rule for inline math.
const MATH_BODY = String.raw`(?:\\.|[^\\\n$])+`
const DISPLAY_MATH = new RegExp(String.raw`^\$\$(?![\s$])${MATH_BODY}(?<!\s)\$\$(?!\d)`)
const INLINE_MATH = new RegExp(String.raw`^\$(?![\s$])${MATH_BODY}(?<!\s)\$(?!\d)`)

/** Whether math opens at the start of `src`, on a load. */
export function opensMath(src: string): boolean {
  return DISPLAY_MATH.test(src) || INLINE_MATH.test(src)
}

const claimMatch =
  (pattern: RegExp): InlineClaim =>
  (src) =>
    pattern.exec(src)?.[0]

// Marked's own inline HTML tag rule, so autolinks stay with marked.
const INLINE_TAG = Lexer.rules.inline.gfm.tag
const VOID_ELEMENTS = new Set(
  "area base br col embed hr img input link meta source track wbr".split(" "),
)
const TAG_NAME = /^<(\/?)([a-zA-Z][\w:-]*)/

function tagAt(src: string): string | undefined {
  return INLINE_TAG.exec(src)?.[0]
}

// How far the close tag is looked for. Each `<` on a line runs this scan, so an unbounded one is
// quadratic on a line of unclosed tags. An element past the cap is kept as its separate tags.
const MAX_SCAN_CHARS = 2000
const MAX_SCAN_TAGS = 64

/** An element open to close on one line (nested same-name tags counted), else a single tag. */
function claimHtml(src: string): string | undefined {
  const tag = tagAt(src)
  if (!tag) return undefined
  const head = TAG_NAME.exec(tag)
  if (!head || head[1] || tag.endsWith("/>")) return tag
  const name = head[2].toLowerCase()
  if (VOID_ELEMENTS.has(name)) return tag

  const window = src.slice(0, MAX_SCAN_CHARS)
  const eol = window.indexOf("\n")
  const line = eol === -1 ? window : window.slice(0, eol)
  let depth = 1
  let i = tag.length
  for (let seen = 0; seen < MAX_SCAN_TAGS && (i = line.indexOf("<", i)) !== -1; seen++) {
    const next = tagAt(line.slice(i))
    const m = next && TAG_NAME.exec(next)
    if (next && m && m[2].toLowerCase() === name) {
      if (m[1]) {
        if (--depth === 0) return line.slice(0, i + next.length)
      } else if (!next.endsWith("/>")) {
        depth++
      }
    }
    i += next ? next.length : 1
  }
  return tag
}

/**
 * The strict highlight rule: a single `=` inside is text, a `==` run is not. The `==` claim
 * below takes what it rejects.
 */
export const STRICT_HIGHLIGHT = /^==(?=[^\s=])((?:\\.|[^\\=\n]|=(?!=))*(?:\\.|[^\s=\\]))?==/

// `==…==` on one line, a char other than space or `=` just inside each delimiter, holding a `==` the mark cannot take.
const EQUALS_SPAN = /^==(?=[^\s=])[^\n]*?(?<=[^\s=])==/

function claimEquals(src: string): string | undefined {
  if (STRICT_HIGHLIGHT.test(src)) return undefined
  // Capped like `claimHtml`, as each `==` on a line runs this scan.
  const raw = src.slice(0, MAX_SCAN_CHARS).match(EQUALS_SPAN)?.[0]
  return raw?.slice(2, -2).includes("=") ? raw : undefined
}

/** Whether a highlight or a `==` chip opens at the start of `src`, on a load. */
export function opensEquals(src: string): boolean {
  return STRICT_HIGHLIGHT.test(src) || claimEquals(src) !== undefined
}

/** Ordered, first claim wins. */
export const INLINE_CLAIMS: InlineClaim[] = [
  claimMatch(DISPLAY_MATH),
  claimMatch(INLINE_MATH),
  claimHtml,
  claimEquals,
]

// Every character a claim can start with.
const CLAIM_START = /\$|<|==/

export const opaqueInlineTokenizer: MarkdownTokenizer = {
  name: OPAQUE_INLINE_NAME,
  level: "inline",

  start(src: string) {
    return src.search(CLAIM_START)
  },

  tokenize(src: string): MarkdownToken | undefined {
    for (const claim of INLINE_CLAIMS) {
      const raw = claim(src)
      if (raw) return { type: OPAQUE_INLINE_NAME, raw, attributes: { raw } }
    }
    return undefined
  },
}

export const OpaqueInline = Node.create({
  name: OPAQUE_INLINE_NAME,
  inline: true,
  group: "inline",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return { raw: { default: "" } }
  },

  parseHTML() {
    return [{ tag: `span[data-type="${OPAQUE_INLINE_NAME}"]` }]
  },

  renderHTML({ node, HTMLAttributes }) {
    return [
      "span",
      mergeAttributes(HTMLAttributes, { "data-type": OPAQUE_INLINE_NAME }),
      (node.attrs.raw ?? "") as string,
    ]
  },

  renderText: ({ node }) => (node.attrs.raw ?? "") as string,

  addNodeView() {
    return ReactNodeViewRenderer(OpaqueInlineView, { as: "span" })
  },

  addKeyboardShortcuts() {
    return { Backspace: () => backspaceDeletesAtom(this.editor, OPAQUE_INLINE_NAME) }
  },

  markdownTokenName: OPAQUE_INLINE_NAME,
  markdownTokenizer: opaqueInlineTokenizer,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(OPAQUE_INLINE_NAME, { raw: (token.attributes?.raw ?? "") as string }),

  renderMarkdown: (node) => ((node.attrs ?? {}) as { raw?: string }).raw ?? "",
})

/**
 * The serializer opens a mark only on text, so a mark around an opaque inline would split
 * around it on save. Such a marked span is kept whole as one opaque inline instead.
 */
export function keepMarkedOpaqueWhole(mark: Mark): Mark {
  return mark.extend({
    parseMarkdown(token, helpers) {
      const tokens = token.tokens ?? []
      const content = helpers.parseInline(tokens)
      if (content.some((node) => node.type === OPAQUE_INLINE_NAME)) {
        return helpers.createNode(OPAQUE_INLINE_NAME, { raw: token.raw })
      }
      // The parent gets the children parsed above, so nested marks parse once.
      const parsed = {
        ...helpers,
        parseInline: (t: MarkdownToken[]) => (t === tokens ? content : helpers.parseInline(t)),
      }
      return this.parent?.(token, parsed) ?? []
    },
  })
}
