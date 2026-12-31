/** `:run{id="…"}` / `:network{…}` / `:report{…}`, an inline atom referencing another project entity. */
import { mergeAttributes, Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { backspaceDeletesAtom } from "./inline-atom"
import { EntityRefNodeView } from "../EntityRefNodeView"
import { isRefKind, REF_KINDS } from "@/workspace/references/kinds"
import { entityRefOpener, formatEntityRef, parseEntityRef, REF_WINDOW } from "@/lib/directive"
import { inlineStart } from "./tokenizer-start"

export const ENTITY_REF_NAME = "entityRef"

const entityRefTokenizer: MarkdownTokenizer = {
  name: ENTITY_REF_NAME,
  level: "inline",

  start: inlineStart(entityRefOpener(REF_KINDS)),

  tokenize(src: string): MarkdownToken | undefined {
    const ref = parseEntityRef(src.slice(0, REF_WINDOW), REF_KINDS)
    return ref
      ? { type: ENTITY_REF_NAME, raw: ref.raw, attributes: { kind: ref.kind, id: ref.id } }
      : undefined
  },
}

export const EntityRefNode = Node.create({
  name: ENTITY_REF_NAME,
  inline: true,
  group: "inline",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return {
      kind: {
        default: null,
        renderHTML: ({ kind }) => ({ "data-kind": kind }),
        parseHTML: (el) => el.getAttribute("data-kind"),
      },
      id: {
        default: null,
        renderHTML: ({ id }) => ({ "data-id": id }),
        parseHTML: (el) => el.getAttribute("data-id"),
      },
    }
  },

  parseHTML() {
    return [
      {
        tag: `span[data-type="${ENTITY_REF_NAME}"]`,
        getAttrs: (el) =>
          isRefKind(el.getAttribute("data-kind") ?? "") && el.getAttribute("data-id")
            ? null
            : false,
      },
    ]
  },

  renderHTML({ HTMLAttributes }) {
    return ["span", mergeAttributes(HTMLAttributes, { "data-type": ENTITY_REF_NAME })]
  },

  addNodeView() {
    return ReactNodeViewRenderer(EntityRefNodeView, { as: "span" })
  },

  addKeyboardShortcuts() {
    return { Backspace: () => backspaceDeletesAtom(this.editor, ENTITY_REF_NAME) }
  },

  markdownTokenName: ENTITY_REF_NAME,
  markdownTokenizer: entityRefTokenizer,

  parseMarkdown: (token, helpers) => {
    const kind = (token.attributes?.kind ?? "") as string
    const id = (token.attributes?.id ?? "") as string
    return helpers.createNode(ENTITY_REF_NAME, { kind, id })
  },

  renderMarkdown: (node) => {
    const attrs = (node.attrs ?? {}) as { kind?: string; id?: string }
    return formatEntityRef(attrs.kind ?? "", attrs.id ?? "")
  },
})
