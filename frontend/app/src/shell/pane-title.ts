/** Where each pane sits on the stage, and the name that position gives it. */
import type { Layout, Node } from "@/workspace/layout/model"

/** A pane's rectangle on the stage, in percent of the stage. */
export interface PaneBox {
  x: number
  y: number
  w: number
  h: number
}

/** Each pane's rectangle, by pane id, from the split sizes. */
export function paneBoxes(layout: Layout): Map<string, PaneBox> {
  const out = new Map<string, PaneBox>()
  const walk = (node: Node, box: PaneBox) => {
    if (node.type === "pane") {
      out.set(node.id, box)
      return
    }
    let at = 0
    for (const { node: child, size } of node.children) {
      const part = (size / 100) * (node.dir === "h" ? box.w : box.h)
      walk(
        child,
        node.dir === "h"
          ? { x: box.x + at, y: box.y, w: part, h: box.h }
          : { x: box.x, y: box.y + at, w: box.w, h: part },
      )
      at += part
    }
  }
  if (layout.root) walk(layout.root, { x: 0, y: 0, w: 100, h: 100 })
  return out
}

/** Names a pane by where it sits, "Stage" for a lone pane. */
export function paneTitle(box: PaneBox, all: PaneBox[]): string {
  if (all.length <= 1) return "Stage"
  const slack = 1
  const mid = (from: number, len: number) => from + len / 2
  const col =
    box.w >= 100 - slack
      ? ""
      : mid(box.x, box.w) < 50 - slack
        ? "left"
        : mid(box.x, box.w) > 50 + slack
          ? "right"
          : "middle"
  const row =
    box.h >= 100 - slack
      ? ""
      : mid(box.y, box.h) < 50 - slack
        ? "top"
        : mid(box.y, box.h) > 50 + slack
          ? "bottom"
          : "middle"
  const words = [row, col].filter(Boolean)
  const title = words.length === 2 && words[0] === words[1] ? "middle" : words.join(" ")
  return (title || "stage").replace(/^./, (c) => c.toUpperCase())
}

/** Names every pane, numbering shared position names in reading order. */
export function paneTitles(boxes: PaneBox[]): string[] {
  const names = boxes.map((b) => paneTitle(b, boxes))
  return names.map((name, i) => {
    const same = boxes
      .map((b, j) => ({ b, j }))
      .filter(({ j }) => names[j] === name)
      .sort((a, c) => a.b.y - c.b.y || a.b.x - c.b.x)
    if (same.length < 2) return name
    return `${name} ${same.findIndex(({ j }) => j === i) + 1}`
  })
}
