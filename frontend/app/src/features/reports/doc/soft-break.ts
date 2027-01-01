/**
 * Keeps a plain line break inside a paragraph through copy and paste. The document holds it as
 * "\n" in the text, which ProseMirror's clipboard parser reads as a hard break. The copied HTML
 * wraps it in a marked span, and the parser turns that back into "\n".
 */
import { Extension } from "@tiptap/core"
import { DOMParser, DOMSerializer, Fragment, Slice } from "@tiptap/pm/model"
import type { Node, ParseOptions, Schema } from "@tiptap/pm/model"
import { Plugin } from "@tiptap/pm/state"

const BREAK_ATTR = "data-soft-break"
/** Stands for the break while the parser runs. A Unicode noncharacter, so no text holds it. */
const PLACEHOLDER = "\uFDD0"

function markBreaks(root: globalThis.Node): void {
  const doc = root.ownerDocument!
  const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const texts: Text[] = []
  while (walker.nextNode()) texts.push(walker.currentNode as Text)
  for (const text of texts) {
    // Code blocks keep their line breaks as they are.
    if (!text.data.includes("\n") || text.parentElement?.closest("pre")) continue
    const parts = text.data.split("\n").flatMap((line, i) => {
      if (i === 0) return [line]
      const span = doc.createElement("span")
      span.setAttribute(BREAK_ATTR, "")
      span.textContent = "\n"
      return [span, line]
    })
    text.replaceWith(...parts)
  }
}

class SoftBreakSerializer extends DOMSerializer {
  serializeFragment(...args: Parameters<DOMSerializer["serializeFragment"]>) {
    const dom = super.serializeFragment(...args)
    // A call with a target is the serializer's own, for the content of a node.
    if (!args[2]) markBreaks(dom)
    return dom
  }
}

function restoreBreaks(fragment: Fragment, schema: Schema): Fragment {
  const nodes: Node[] = []
  fragment.forEach((node) => {
    if (node.isText) nodes.push(schema.text(node.text!.replaceAll(PLACEHOLDER, "\n"), node.marks))
    else nodes.push(node.copy(restoreBreaks(node.content, schema)))
  })
  return Fragment.fromArray(nodes)
}

class SoftBreakParser extends DOMParser {
  parseSlice(dom: globalThis.Node, options?: ParseOptions): Slice {
    const breaks = (dom as Element).querySelectorAll(`span[${BREAK_ATTR}]`)
    for (const span of breaks) span.replaceWith(PLACEHOLDER)
    const slice = super.parseSlice(dom, options)
    if (breaks.length === 0) return slice
    return new Slice(restoreBreaks(slice.content, this.schema), slice.openStart, slice.openEnd)
  }
}

export const SoftBreakClipboard = Extension.create({
  name: "softBreakClipboard",
  addProseMirrorPlugins() {
    const { schema } = this.editor
    const { nodes, marks } = DOMSerializer.fromSchema(schema)
    return [
      new Plugin({
        props: {
          clipboardSerializer: new SoftBreakSerializer(nodes, marks),
          clipboardParser: new SoftBreakParser(schema, DOMParser.fromSchema(schema).rules),
        },
      }),
    ]
  },
})
