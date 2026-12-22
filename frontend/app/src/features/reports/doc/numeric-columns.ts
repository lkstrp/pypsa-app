/** Marks cells of numeric report table columns with `data-numeric` for right-alignment. */
import { Extension } from "@tiptap/core"
import type { Node as PMNode } from "@tiptap/pm/model"
import { Plugin, PluginKey } from "@tiptap/pm/state"
import { Decoration, DecorationSet } from "@tiptap/pm/view"
import { TableMap } from "@tiptap/pm/tables"

// Letter units stay short (`GW`, `MWh`) so a trailing word like `target` does not pass as one.
const UNIT = "(?:\\p{L}{1,4}(?!\\p{L})|[€$£/²³·])+"
const NUMBER = new RegExp(
  `^[+\\-−±]?[€$£]?\\d+(?:[,\u202f\u2009 ]\\d{3})*(?:[.,]\\d+)?(?:\\s*(?:%|${UNIT}))?$`,
  "u",
)
const EMPTY = /^(?:[-–—]|n\/a)?$/i

export function isNumericCell(text: string): boolean {
  return NUMBER.test(text.trim())
}

function columnDecorations(doc: PMNode): Decoration[] {
  const out: Decoration[] = []
  doc.descendants((table, tablePos) => {
    if (table.type.name !== "table") return true
    const map = TableMap.get(table)
    for (let col = 0; col < map.width; col++) {
      let numeric = false
      let ok = true
      const cells: { node: PMNode; pos: number }[] = []
      const seen = new Set<number>()
      for (let row = 0; row < map.height && ok; row++) {
        const rel = map.map[row * map.width + col]
        if (seen.has(rel)) continue
        seen.add(rel)
        const node = table.nodeAt(rel)
        if (!node) continue
        if (Number(node.attrs.colspan ?? 1) > 1) continue
        cells.push({ node, pos: tablePos + 1 + rel })
        if (node.type.name === "tableHeader") continue
        const text = node.textContent.trim()
        if (EMPTY.test(text)) continue
        if (isNumericCell(text)) numeric = true
        else ok = false
      }
      if (numeric && ok) {
        for (const { node, pos } of cells) {
          out.push(Decoration.node(pos, pos + node.nodeSize, { "data-numeric": "" }))
        }
      }
    }
    return false
  })
  return out
}

export function numericColumns() {
  return Extension.create({
    name: "numericColumns",
    addProseMirrorPlugins() {
      return [
        new Plugin({
          key: new PluginKey("numericColumns"),
          state: {
            init: (_, { doc }) => DecorationSet.create(doc, columnDecorations(doc)),
            apply: (tr, old) =>
              tr.docChanged ? DecorationSet.create(tr.doc, columnDecorations(tr.doc)) : old,
          },
          props: {
            decorations(state) {
              return this.getState(state)
            },
          },
        }),
      ]
    },
  })
}
