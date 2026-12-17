export const MAX_PANES = 4
/** How many recently opened surfaces a project remembers. */
export const RECENT_CAP = 8

export interface SurfaceRef {
  kind: string
  /** The renderer's `encodeId` output. */
  id: string
}

export interface Tab {
  ref: SurfaceRef
  pinned: boolean
  byAssistant: boolean
}

export interface Pane {
  type: "pane"
  id: string
  tabs: Tab[]
  /** Index into `tabs`. */
  active: number
}

export type Dir = "h" | "v"

export interface Split {
  type: "split"
  id: string
  dir: Dir
  /** Sizes are whole percent summing to 100. */
  children: { node: Node; size: number }[]
}

export type Node = Pane | Split

export interface Layout {
  root: Node | null
}

export type Edge = "left" | "right" | "top" | "bottom"

export type TabFlags = Partial<Pick<Tab, "pinned" | "byAssistant">>

export const EMPTY_LAYOUT: Layout = { root: null }

// Helpers

export function refKey(ref: SurfaceRef): string {
  return `${ref.kind}:${ref.id}`
}

export function listPanes(layout: Layout): Pane[] {
  const out: Pane[] = []
  const walk = (node: Node) => {
    if (node.type === "pane") out.push(node)
    else node.children.forEach((c) => walk(c.node))
  }
  if (layout.root) walk(layout.root)
  return out
}

export function findPane(layout: Layout, paneId: string): Pane | undefined {
  return listPanes(layout).find((p) => p.id === paneId)
}

export function findTabPane(layout: Layout, ref: SurfaceRef): Pane | undefined {
  const key = refKey(ref)
  return listPanes(layout).find((p) => p.tabs.some((t) => refKey(t.ref) === key))
}

export function findSplit(layout: Layout, splitId: string): Split | undefined {
  let found: Split | undefined
  const walk = (node: Node) => {
    if (node.type !== "split") return
    if (node.id === splitId) found = node
    node.children.forEach((c) => walk(c.node))
  }
  if (layout.root) walk(layout.root)
  return found
}

function allIds(layout: Layout): string[] {
  const out: string[] = []
  const walk = (node: Node) => {
    out.push(node.id)
    if (node.type === "split") node.children.forEach((c) => walk(c.node))
  }
  if (layout.root) walk(layout.root)
  return out
}

/** Next unused id of the form `<prefix><n>`. */
function freshId(layout: Layout, prefix: "p" | "s"): string {
  let max = 0
  for (const id of allIds(layout)) {
    const m = new RegExp(`^${prefix}(\\d+)$`).exec(id)
    if (m) max = Math.max(max, Number(m[1]))
  }
  return `${prefix}${max + 1}`
}

/** Renumbers every node id (`p1..`, `s1..`) in document order. For codecs that build trees. */
export function reid(layout: Layout): Layout {
  let p = 0
  let s = 0
  const walk = (node: Node): Node =>
    node.type === "pane"
      ? { ...node, id: `p${++p}` }
      : {
          ...node,
          id: `s${++s}`,
          children: node.children.map((c) => ({ ...c, node: walk(c.node) })),
        }
  return { root: layout.root ? walk(layout.root) : null }
}

// Normalize

/** Scales weights to whole percent summing to 100 (largest remainder), each child at least 1. */
function rebalance(weights: number[]): number[] {
  const n = weights.length
  const total = weights.reduce((a, b) => a + b, 0)
  const scaled = total > 0 ? weights.map((w) => (w / total) * 100) : weights.map(() => 100 / n)
  const floors = scaled.map(Math.floor)
  let left = 100 - floors.reduce((a, b) => a + b, 0)
  const order = scaled
    .map((v, i) => ({ i, r: v - Math.floor(v) }))
    .sort((a, b) => b.r - a.r || a.i - b.i)
  for (const { i } of order) {
    if (left <= 0) break
    floors[i] += 1
    left -= 1
  }
  // The codec rejects a size of 0.
  for (let i = 0; i < n; i++) {
    if (floors[i] >= 1) continue
    floors[floors.indexOf(Math.max(...floors))] -= 1
    floors[i] = 1
  }
  return floors
}

function normNode(node: Node, seen: Set<string>): Node | null {
  if (node.type === "pane") {
    const tabs = node.tabs.filter((t) => {
      const key = refKey(t.ref)
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
    if (tabs.length === 0) return null
    const active = Number.isInteger(node.active) ? node.active : 0
    return { ...node, tabs, active: active >= 0 && active < tabs.length ? active : 0 }
  }
  const kids: { node: Node; weight: number }[] = []
  for (const c of node.children) {
    const n = normNode(c.node, seen)
    if (!n) continue
    if (n.type === "split" && n.dir === node.dir) {
      const inner = n.children.reduce((a, b) => a + b.size, 0) || 1
      for (const g of n.children) kids.push({ node: g.node, weight: (g.size / inner) * c.size })
    } else {
      kids.push({ node: n, weight: c.size })
    }
  }
  if (kids.length === 0) return null
  if (kids.length === 1) return kids[0].node
  const sizes = rebalance(
    kids.map((k) => (Number.isFinite(k.weight) && k.weight > 0 ? k.weight : 0)),
  )
  return { ...node, children: kids.map((k, i) => ({ node: k.node, size: sizes[i] })) }
}

/** Restores every layout invariant except the pane cap, which operations enforce. */
export function normalize(layout: Layout): Layout {
  if (!layout.root) return layout
  const firstPane = listPanes(layout)[0]
  const root = normNode(layout.root, new Set())
  if (root) return { root }
  return { root: firstPane ? { ...firstPane, tabs: [], active: 0 } : null }
}

// Operations

function mapNode(node: Node, fn: (n: Node) => Node): Node {
  const mapped: Node =
    node.type === "split"
      ? { ...node, children: node.children.map((c) => ({ ...c, node: mapNode(c.node, fn) })) }
      : node
  return fn(mapped)
}

function mapNodes(layout: Layout, fn: (n: Node) => Node): Layout {
  return layout.root ? { root: mapNode(layout.root, fn) } : layout
}

function mapPanes(layout: Layout, fn: (p: Pane) => Pane): Layout {
  return mapNodes(layout, (n) => (n.type === "pane" ? fn(n) : n))
}

function withoutTab(layout: Layout, ref: SurfaceRef): Layout {
  const key = refKey(ref)
  return mapPanes(layout, (p) => {
    const i = p.tabs.findIndex((t) => refKey(t.ref) === key)
    if (i < 0) return p
    const tabs = p.tabs.filter((_, j) => j !== i)
    const active = i < p.active ? p.active - 1 : p.active
    return { ...p, tabs, active: Math.min(active, Math.max(tabs.length - 1, 0)) }
  })
}

function findTab(layout: Layout, ref: SurfaceRef): Tab | undefined {
  const key = refKey(ref)
  for (const p of listPanes(layout)) {
    const t = p.tabs.find((x) => refKey(x.ref) === key)
    if (t) return t
  }
  return undefined
}

function newTab(ref: SurfaceRef, flags?: TabFlags): Tab {
  return { ref, pinned: false, byAssistant: false, ...flags }
}

function guardCap(before: Layout, after: Layout): Layout {
  return listPanes(after).length > MAX_PANES ? before : after
}

/** Without `paneId` (or with an unknown one) the tab goes to the first pane. */
export function open(layout: Layout, ref: SurfaceRef, paneId?: string, flags?: TabFlags): Layout {
  if (findTabPane(layout, ref)) return activate(layout, ref)
  if (!layout.root) {
    return { root: { type: "pane", id: "p1", tabs: [newTab(ref, flags)], active: 0 } }
  }
  const target = (paneId && findPane(layout, paneId)) || listPanes(layout)[0]
  return normalize(
    mapPanes(layout, (p) =>
      p.id === target.id
        ? { ...p, tabs: [...p.tabs, newTab(ref, flags)], active: p.tabs.length }
        : p,
    ),
  )
}

export function close(layout: Layout, ref: SurfaceRef): Layout {
  if (!findTabPane(layout, ref)) return layout
  return normalize(withoutTab(layout, ref))
}

export function activate(layout: Layout, ref: SurfaceRef): Layout {
  const key = refKey(ref)
  const pane = findTabPane(layout, ref)
  if (!pane) return layout
  const index = pane.tabs.findIndex((t) => refKey(t.ref) === key)
  if (pane.active === index) return layout
  return mapPanes(layout, (p) => (p.id === pane.id ? { ...p, active: index } : p))
}

/** `index` is a position in the target pane's tab list after the tab has been taken out. */
export function moveTab(layout: Layout, ref: SurfaceRef, paneId: string, index: number): Layout {
  const tab = findTab(layout, ref)
  if (!tab || !findPane(layout, paneId)) return layout
  return normalize(
    mapPanes(withoutTab(layout, ref), (p) => {
      if (p.id !== paneId) return p
      const at = Math.max(0, Math.min(index, p.tabs.length))
      return { ...p, tabs: [...p.tabs.slice(0, at), tab, ...p.tabs.slice(at)], active: at }
    }),
  )
}

/** Splits `paneId` and puts the tab in the new pane on `edge`. The ref may be new to the stage; `flags` apply only then. */
export function splitAt(
  layout: Layout,
  ref: SurfaceRef,
  paneId: string,
  edge: Edge,
  flags?: TabFlags,
): Layout {
  const target = findPane(layout, paneId)
  if (!target) return layout
  if (target.tabs.length === 1 && refKey(target.tabs[0].ref) === refKey(ref)) return layout
  const fresh: Pane = {
    type: "pane",
    id: freshId(layout, "p"),
    tabs: [findTab(layout, ref) ?? newTab(ref, flags)],
    active: 0,
  }
  const splitId = freshId(layout, "s")
  const dir: Dir = edge === "left" || edge === "right" ? "h" : "v"
  const first = edge === "left" || edge === "top"
  const placed = mapNodes(withoutTab(layout, ref), (n) => {
    if (n.type !== "pane" || n.id !== paneId) return n
    const pair = first ? [fresh, n] : [n, fresh]
    return { type: "split", id: splitId, dir, children: pair.map((node) => ({ node, size: 50 })) }
  })
  return guardCap(layout, normalize(placed))
}

/** Adds a new pane holding the tab as child `index` (0..children.length) of the split. */
export function insertAtGap(
  layout: Layout,
  ref: SurfaceRef,
  splitId: string,
  index: number,
  flags?: TabFlags,
): Layout {
  if (!findSplit(layout, splitId)) return layout
  const fresh: Pane = {
    type: "pane",
    id: freshId(layout, "p"),
    tabs: [findTab(layout, ref) ?? newTab(ref, flags)],
    active: 0,
  }
  const placed = mapNodes(withoutTab(layout, ref), (n) => {
    if (n.type !== "split" || n.id !== splitId) return n
    const count = n.children.length
    const at = Math.max(0, Math.min(index, count))
    const kids = n.children.map((c) => ({ ...c, size: (c.size * count) / (count + 1) }))
    kids.splice(at, 0, { node: fresh, size: 100 / (count + 1) })
    return { ...n, children: kids }
  })
  return guardCap(layout, normalize(placed))
}

export function resize(layout: Layout, splitId: string, sizes: number[]): Layout {
  const target = findSplit(layout, splitId)
  if (!target || target.children.length !== sizes.length) return layout
  if (!sizes.every((s) => Number.isFinite(s) && s >= 0)) return layout
  return normalize(
    mapNodes(layout, (n) =>
      n.type === "split" && n.id === splitId
        ? { ...n, children: n.children.map((c, i) => ({ ...c, size: sizes[i] })) }
        : n,
    ),
  )
}

export function pin(layout: Layout, ref: SurfaceRef, pinned: boolean): Layout {
  const key = refKey(ref)
  if (!findTabPane(layout, ref)) return layout
  return mapPanes(layout, (p) => ({
    ...p,
    tabs: p.tabs.map((t) => (refKey(t.ref) === key ? { ...t, pinned } : t)),
  }))
}

/** Replaces the whole layout, refusing more than four panes. Tabs already on the stage keep their browser-only flags. */
export function apply(current: Layout, next: Layout): Layout {
  const normalized = normalize(next)
  if (listPanes(normalized).length > MAX_PANES) return current
  const flags = new Map(
    listPanes(current).flatMap((p) => p.tabs.map((t) => [refKey(t.ref), t] as const)),
  )
  return mapPanes(normalized, (p) => ({
    ...p,
    tabs: p.tabs.map((t) => {
      const own = flags.get(refKey(t.ref))
      return own ? { ...t, pinned: own.pinned, byAssistant: own.byAssistant } : t
    }),
  }))
}
