/** The retired split-tree layout: kept to read stored and agent-written trees. */
import { isRecord } from "@/lib/persisted"
import { MAX_GROUPS, fold, normalize, type Group, type Layout, type Tab } from "./model"

export interface TreePane {
  type: "pane"
  id: string
  tabs: Tab[]
  active: number
}

interface TreeSplit {
  type: "split"
  id: string
  dir: "h" | "v"
  children: { node: TreeNode; size: number }[]
}

export type TreeNode = TreePane | TreeSplit

export const isString = (v: unknown): v is string => typeof v === "string" && v !== ""

export function parseTab(raw: unknown): Tab | null {
  if (!isRecord(raw) || !isRecord(raw.ref)) return null
  const { kind, id } = raw.ref
  if (!isString(kind) || typeof id !== "string") return null
  return {
    ref: { kind, id },
    pinned: raw.pinned === true,
    byAssistant: raw.byAssistant === true,
  }
}

export function parseStoredTree(raw: unknown): TreeNode | null {
  if (!isRecord(raw) || !isString(raw.id)) return null
  if (raw.type === "pane") {
    if (!Array.isArray(raw.tabs)) return null
    const tabs = raw.tabs.map(parseTab)
    if (tabs.some((t) => t === null)) return null
    const active = typeof raw.active === "number" && Number.isInteger(raw.active) ? raw.active : 0
    return { type: "pane", id: raw.id, tabs: tabs as Tab[], active }
  }
  if (raw.type === "split" && (raw.dir === "h" || raw.dir === "v") && Array.isArray(raw.children)) {
    const children: { node: TreeNode; size: number }[] = []
    for (const c of raw.children) {
      const node = isRecord(c) ? parseStoredTree(c.node) : null
      if (!node || !isRecord(c) || typeof c.size !== "number" || !Number.isFinite(c.size))
        return null
      children.push({ node, size: c.size })
    }
    return { type: "split", id: raw.id, dir: raw.dir, children }
  }
  return null
}

function panesOf(node: TreeNode): TreePane[] {
  return node.type === "pane" ? [node] : node.children.flatMap((c) => panesOf(c.node))
}

function groupOf(node: TreeNode, size: number): Group {
  const panes = panesOf(node)
  const first = panes[0]
  return {
    id: "",
    tabs: panes.flatMap((p) => p.tabs),
    active: first?.active ?? 0,
    size,
  }
}

/** One group per child of a top-level `h` split, else one group, extras past 3 fold into the third. */
export function fromTree(node: TreeNode): Layout {
  const groups =
    node.type === "split" && node.dir === "h"
      ? node.children.map((c) => groupOf(c.node, c.size))
      : [groupOf(node, 100)]
  return normalize(fold({ groups }, MAX_GROUPS))
}
