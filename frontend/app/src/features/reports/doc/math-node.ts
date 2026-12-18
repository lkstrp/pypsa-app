/** The dollar rule: which `$` source is math, written back exactly as read. */
import { Extension, type Editor } from "@tiptap/core"
import { BlockMath, InlineMath } from "@tiptap/extension-mathematics"
import "katex/dist/katex.min.css"
import { backspaceDeletesAtom } from "./inline-atom"
import { opaqueToken } from "./opaque-block"

/** Refuses `\href` and `\url`, caps sizes such as `\rule` at 20em, and draws bad LaTeX as `span.katex-error` instead of throwing. */
export const KATEX_OPTIONS = { trust: false, throwOnError: false, maxSize: 20 }

// Pandoc's rule for inline math.
const MATH_BODY = String.raw`(?:\\.|[^\\\n$])+`
export const INLINE_MATH = new RegExp(String.raw`^\$(?![\s$])${MATH_BODY}(?<!\s)\$(?!\d)`)

/** A one-line `$$…$$`, which is not a typed node. */
export const INLINE_DISPLAY_MATH = new RegExp(
  String.raw`^\$\$(?![\s$])${MATH_BODY}(?<!\s)\$\$(?!\d)`,
)

/** A `$$` line, a body with no blank line, and the next `$$` line. */
export const BLOCK_MATH = /^\$\$[ \t]*\n(?![ \t]*\n)(?:(?!\n[ \t]*\n)[\s\S])*?\n\$\$[ \t]*(?:\n|$)/

/** Whether math opens at the start of `src`, on a load. */
export function opensMath(src: string): boolean {
  return INLINE_DISPLAY_MATH.test(src) || INLINE_MATH.test(src)
}

/** A `BLOCK_MATH` match whose `$$` lines carry nothing else, so `renderMarkdown` writes it back unchanged. */
const BARE_FENCES = /^\$\$\n[\s\S]*\n\$\$\n?$/

/** The lines between the fences of a `BLOCK_MATH` match. */
function blockLatex(raw: string): string {
  return raw.replace(/^\$\$[ \t]*\n/, "").replace(/\n\$\$[ \t]*(?:\n|$)$/, "")
}

const latexOf = (node: { attrs?: Record<string, unknown> }) => (node.attrs?.latex ?? "") as string

const ReportInlineMath = InlineMath.configure({
  katexOptions: KATEX_OPTIONS,
}).extend({
  markdownTokenizer: {
    name: "inlineMath",
    level: "inline",
    start: (src: string) => src.search(/\$/),
    tokenize: (src: string) => {
      const raw = INLINE_MATH.exec(src)?.[0]
      if (!raw) return undefined
      return {
        type: "inlineMath",
        raw,
        attributes: { latex: raw.slice(1, -1) },
      }
    },
  },
  parseMarkdown: (token, helpers) =>
    helpers.createNode("inlineMath", {
      latex: (token.attributes?.latex ?? "") as string,
    }),
  renderMarkdown: (node) => `$${latexOf(node)}$`,
  renderText: ({ node }) => `$${latexOf(node)}$`,
  addInputRules: () => [],
  addKeyboardShortcuts() {
    return { Backspace: () => backspaceDeletesAtom(this.editor, "inlineMath") }
  },
})

const ReportBlockMath = BlockMath.configure({
  katexOptions: { ...KATEX_OPTIONS, displayMode: true },
}).extend({
  markdownTokenizer: {
    name: "blockMath",
    level: "block",
    // marked already passes `src.slice(1)`, so a line start is a match after a newline.
    start: (src: string) => {
      const match = /(?<=\n)\$\$/.exec(src)
      return match ? match.index : -1
    },
    tokenize: (src: string) => {
      const raw = BLOCK_MATH.exec(src)?.[0]
      if (!raw) return undefined
      // Trailing whitespace on a fence would be lost on save, so that block stays verbatim.
      if (!BARE_FENCES.test(raw)) return opaqueToken(raw)
      return { type: "blockMath", raw, attributes: { latex: blockLatex(raw) } }
    },
  },
  parseMarkdown: (token, helpers) =>
    helpers.createNode("blockMath", {
      latex: (token.attributes?.latex ?? "") as string,
    }),
  renderMarkdown: (node) => `$$\n${latexOf(node)}\n$$`,
  renderText: ({ node }) => `$$\n${latexOf(node)}\n$$`,
  addInputRules: () => [],
})

export type MathTarget = {
  pos: number
  type: "inlineMath" | "blockMath"
  latex: string
}

/** One store per editor, bridging a clicked formula and `MathEditPopover`. */
export interface MathEditStore {
  target: MathTarget | null
  open(node: { type: { name: string }; attrs: Record<string, unknown> }, pos: number): void
  close(): void
  subscribe(fn: () => void): () => void
}

function createMathEditStore(): MathEditStore & { editor: Editor | null } {
  const listeners = new Set<() => void>()
  const set = (target: MathTarget | null) => {
    store.target = target
    listeners.forEach((fn) => fn())
  }
  const store: MathEditStore & { editor: Editor | null } = {
    editor: null,
    target: null,
    open: (node, pos) =>
      set({
        pos,
        type: node.type.name === "blockMath" ? "blockMath" : "inlineMath",
        latex: latexOf(node),
      }),
    close: () => {
      if (store.target) set(null)
    },
    subscribe: (fn) => {
      listeners.add(fn)
      return () => void listeners.delete(fn)
    },
  }
  return store
}

/** `onClick` checks editability at click time, since the official view reads it once and `setEditable` flips later. */
export function reportMathExtensions() {
  const store = createMathEditStore()
  const onClick = (
    node: { type: { name: string }; attrs: Record<string, unknown> },
    pos: number,
  ) => {
    if (store.editor?.isEditable) store.open(node, pos)
  }
  const MathEdit = Extension.create({
    name: "mathEdit",
    // Tiptap gives each hook a shallow copy of storage, so the live store is wired on once the editor exists.
    addStorage: () => ({}),
    onBeforeCreate() {
      store.editor = this.editor
      Object.defineProperty(this.storage, "target", {
        get: () => store.target,
        enumerable: true,
      })
      Object.assign(this.storage, {
        open: store.open,
        close: store.close,
        subscribe: store.subscribe,
      })
    },
    onDestroy() {
      store.editor = null
    },
  })
  return {
    blockMath: ReportBlockMath.configure({ onClick }),
    inlineMath: ReportInlineMath.configure({ onClick }),
    mathEdit: MathEdit,
  }
}
