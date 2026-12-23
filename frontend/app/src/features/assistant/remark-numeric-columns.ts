/** Right-aligns the numeric columns of every answer table, whatever the author wrote. */
import type { Nodes, Root, Table } from "mdast"
import { visit } from "unist-util-visit"
import { isNumericColumn } from "@/lib/numeric-cells"

/** A cell's text: nested text and inline code joined. A reference chip counts as text, never a number. */
function cellText(node: Nodes): string {
  if (node.type === "text" || node.type === "inlineCode") return node.value
  if ((node.type as string) === "entityRef") return "ref"
  return "children" in node ? (node.children as Nodes[]).map(cellText).join("") : ""
}

function alignNumericColumns(table: Table) {
  const [, ...body] = table.children
  const width = Math.max(0, ...table.children.map((row) => row.children.length))
  const align = table.align ? [...table.align] : []
  for (let col = 0; col < width; col++) {
    const cells = body.map((row) => (row.children[col] ? cellText(row.children[col]) : ""))
    if (isNumericColumn(cells)) align[col] = "right"
  }
  table.align = align
}

export function remarkNumericColumns() {
  return (tree: Root) => {
    visit(tree, "table", alignNumericColumns)
  }
}
