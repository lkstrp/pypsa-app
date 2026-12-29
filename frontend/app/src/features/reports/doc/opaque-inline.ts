/**
 * Inline counterpart of `OpaqueBlock`: a span the editor has no typed node for, kept as one
 * `raw` string and written back verbatim. `INLINE_CLAIMS` is the single list of what it claims,
 * so a new inline syntax only has to add a claim there, plus a look in the view if the source
 * chip does not fit.
 */
import { mergeAttributes, Node } from "@tiptap/core"
import type { Mark } from "@tiptap/core"
import { Lexer } from "marked"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { backspaceDeletesAtom } from "./inline-atom"
import { OpaqueInlineView } from "../OpaqueInlineView"
import { INLINE_DISPLAY_MATH } from "./math-node"
import { inlineScope } from "./report-marked"
import { inlineStart } from "./tokenizer-start"

export const OPAQUE_INLINE_NAME = "opaqueInline"

/** Returns the raw prefix of `src` it claims, or undefined. */
type InlineClaim = (src: string) => string | undefined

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

/**
 * What reads to the end of the source when it is unclosed, group 1 its kind. An element tag needs
 * no entry, as it ends at the first `<` outside a quoted value and so few of them can overlap.
 */
const FAR_OPENER = /^<(\?|!--|!\[CDATA\[|!(?=[a-zA-Z]+\s))/

/**
 * The tag at the start of `src` however long, so that a `data:` image survives a save. `missed`
 * holds the kinds found unclosed earlier in the same text, which no later opener can close either.
 */
function longTagAt(src: string, missed: Set<string>): string | undefined {
  const kind = FAR_OPENER.exec(src)?.[1]
  if (kind && missed.has(kind)) return undefined
  const tag = tagAt(src)
  if (kind && !tag) missed.add(kind)
  return tag
}

// Claims run at every inline step, so an unbounded read is quadratic on a line of unclosed openers.
const MAX_SCAN_CHARS = 2000
const MAX_SCAN_TAGS = 64

/** An element open to close on one line (nested same-name tags counted), else a single tag. */
function claimHtml(src: string): string | undefined {
  const tag = longTagAt(src, inlineScope().missed)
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
  const missed = new Set<string>()
  for (let seen = 0; seen < MAX_SCAN_TAGS && (i = line.indexOf("<", i)) !== -1; seen++) {
    const next = longTagAt(line.slice(i), missed)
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

const LABEL_END = /[\]\s]/g

/** `[^label]`, the label non-empty with no whitespace or `]`. */
function claimFootnote(src: string): string | undefined {
  if (!src.startsWith("[^")) return undefined
  const head = src.slice(0, MAX_SCAN_CHARS)
  // A pattern for the whole reference would backtrack over an unclosed label.
  LABEL_END.lastIndex = 2
  const end = LABEL_END.exec(head)
  return end && end[0] === "]" && end.index > 2 ? head.slice(0, end.index + 1) : undefined
}

/** What a claim takes, so its chip can pick a look. */
export type InlineKind = "doubleDollar" | "html" | "equals" | "footnoteRef"

/** Ordered, first claim wins. */
const INLINE_CLAIMS: { kind: InlineKind; claim: InlineClaim }[] = [
  // Uncapped, as its body stops at the next `$` and a cut one would re-pair the dollars after it.
  { kind: "doubleDollar", claim: claimMatch(INLINE_DISPLAY_MATH) },
  { kind: "html", claim: claimHtml },
  { kind: "equals", claim: claimEquals },
  { kind: "footnoteRef", claim: claimFootnote },
]

// Every character a claim can start with.
const CLAIM_START = /\$|<|==|\[\^/

/**
 * The kind of the first claim that takes all of `raw`. Undefined for a marked span kept whole,
 * such as `**Term[^1]**`.
 */
export function inlineKind(raw: string): InlineKind | undefined {
  return INLINE_CLAIMS.find(({ claim }) => claim(raw) === raw)?.kind
}

/** The label of a footnote reference, `1` for `[^1]`. */
export function footnoteLabel(raw: string): string | undefined {
  return claimFootnote(raw)?.slice(2, -1)
}

export const opaqueInlineTokenizer: MarkdownTokenizer = {
  name: OPAQUE_INLINE_NAME,
  level: "inline",

  start: inlineStart(CLAIM_START),

  tokenize(src: string): MarkdownToken | undefined {
    for (const { claim } of INLINE_CLAIMS) {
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
    return {
      raw: {
        default: "",
        // The view may show less than the source, so the HTML carries it whole for a paste.
        renderHTML: ({ raw }) => ({ "data-raw": raw }),
        parseHTML: (el) => el.getAttribute("data-raw") ?? el.textContent ?? "",
      },
    }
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
      if (content.some((node) => node.type === OPAQUE_INLINE_NAME || node.type === "inlineMath")) {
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
