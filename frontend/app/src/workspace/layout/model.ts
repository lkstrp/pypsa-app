export const MAX_GROUPS = 3
/** The cap below `WIDE_MIN_PX`. */
export const NARROW_MAX_GROUPS = 2
export const WIDE_MIN_PX = 1440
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

export interface Group {
  id: string
  tabs: Tab[]
  /** Index into `tabs`. */
  active: number
  /** Whole percent of the row; sizes sum to 100. */
  size: number
}

export interface Layout {
  groups: Group[]
}

export type Side = "left" | "right"

export type TabFlags = Partial<Pick<Tab, "pinned" | "byAssistant">>

export const EMPTY_LAYOUT: Layout = { groups: [] }

export function refKey(ref: SurfaceRef): string {
  return `${ref.kind}:${ref.id}`
}

export function listTabs(layout: Layout): Tab[] {
  return layout.groups.flatMap((g) => g.tabs)
}

export function findGroup(layout: Layout, id: string): Group | undefined {
  return layout.groups.find((g) => g.id === id)
}

export function findTabGroup(layout: Layout, ref: SurfaceRef): Group | undefined {
  const key = refKey(ref)
  return layout.groups.find((g) => g.tabs.some((t) => refKey(t.ref) === key))
}

/** Whole percents summing to 100 in proportion to `weights`, by largest remainder, each at least 1. */
function distribute(weights: number[]): number[] {
  const n = weights.length
  if (n === 0) return []
  const clean = weights.map((w) => (Number.isFinite(w) && w > 0 ? w : 0))
  const total = clean.reduce((a, b) => a + b, 0)
  const exact = clean.map((w) => (total > 0 ? (w / total) * 100 : 100 / n))
  const out = exact.map(Math.floor)
  let left = 100 - out.reduce((a, b) => a + b, 0)
  const order = exact
    .map((e, i) => [e - Math.floor(e), i] as const)
    .sort((a, b) => b[0] - a[0] || a[1] - b[1])
  for (let k = 0; left > 0; k = (k + 1) % n, left--) out[order[k][1]]++
  for (let i = 0; i < n; i++) {
    while (out[i] < 1) {
      let widest = 0
      for (let j = 1; j < n; j++) if (out[j] > out[widest]) widest = j
      out[widest]--
      out[i]++
    }
  }
  return out
}

export function normalize(layout: Layout): Layout {
  const seen = new Set<string>()
  const kept: Group[] = []
  for (const g of layout.groups) {
    const tabs = g.tabs.filter((t) => {
      const key = refKey(t.ref)
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
    if (tabs.length === 0) continue
    const active = Number.isInteger(g.active) ? Math.min(Math.max(g.active, 0), tabs.length - 1) : 0
    kept.push({ ...g, tabs, active })
  }
  const sizes = distribute(kept.map((g) => g.size))
  return {
    groups: kept.map((g, i) => ({ ...g, id: `g${i + 1}`, size: sizes[i] })),
  }
}

/** Drops empty groups; each one's size goes to its left neighbour, or the right one for the first. */
function dropEmpty(groups: Group[]): Group[] {
  const out = groups.map((g) => ({ ...g }))
  for (let i = 0; i < out.length;) {
    if (out[i].tabs.length > 0) {
      i++
      continue
    }
    const neighbour = out[i - 1] ?? out[i + 1]
    if (neighbour) neighbour.size += out[i].size
    out.splice(i, 1)
  }
  return out
}

function withoutTab(groups: Group[], ref: SurfaceRef): Group[] {
  const key = refKey(ref)
  return groups.map((g) => {
    const at = g.tabs.findIndex((t) => refKey(t.ref) === key)
    if (at < 0) return g
    const active = at < g.active ? g.active - 1 : g.active
    return { ...g, tabs: g.tabs.filter((_, i) => i !== at), active }
  })
}

export function open(
  layout: Layout,
  ref: SurfaceRef,
  groupId?: string,
  flags: TabFlags = {},
): Layout {
  if (findTabGroup(layout, ref)) return activate(layout, ref)
  const newTab: Tab = {
    ref,
    pinned: flags.pinned ?? false,
    byAssistant: flags.byAssistant ?? false,
  }
  if (layout.groups.length === 0) {
    return normalize({
      groups: [{ id: "g1", tabs: [newTab], active: 0, size: 100 }],
    })
  }
  const target = (groupId && findGroup(layout, groupId)) || layout.groups[0]
  return normalize({
    groups: layout.groups.map((g) =>
      g === target ? { ...g, tabs: [...g.tabs, newTab], active: g.tabs.length } : g,
    ),
  })
}

export function close(layout: Layout, ref: SurfaceRef): Layout {
  if (!findTabGroup(layout, ref)) return layout
  return normalize({ groups: dropEmpty(withoutTab(layout.groups, ref)) })
}

export function activate(layout: Layout, ref: SurfaceRef): Layout {
  const key = refKey(ref)
  return {
    groups: layout.groups.map((g) => {
      const at = g.tabs.findIndex((t) => refKey(t.ref) === key)
      return at < 0 || at === g.active ? g : { ...g, active: at }
    }),
  }
}

export function moveTab(layout: Layout, ref: SurfaceRef, groupId: string, index: number): Layout {
  const from = findTabGroup(layout, ref)
  const to = findGroup(layout, groupId)
  if (!from || !to) return layout
  const moving = from.tabs.find((t) => refKey(t.ref) === refKey(ref))!
  const groups = withoutTab(layout.groups, ref).map((g) => {
    if (g.id !== groupId) return g
    const at = Math.min(Math.max(index, 0), g.tabs.length)
    const tabs = [...g.tabs.slice(0, at), moving, ...g.tabs.slice(at)]
    return { ...g, tabs, active: at }
  })
  return normalize({ groups: dropEmpty(groups) })
}

export function newGroup(
  layout: Layout,
  ref: SurfaceRef,
  opts: {
    side: Side
    of: string | null
    max: number
    size?: number
    flags?: TabFlags
  },
): Layout {
  const from = findTabGroup(layout, ref)
  if (from && layout.groups.length === 1 && from.tabs.length === 1) return layout
  const emptied = from !== undefined && from.tabs.length === 1
  if (layout.groups.length - (emptied ? 1 : 0) + 1 > opts.max) return layout
  if (emptied && opts.of === from.id) return layout

  const existing = from?.tabs.find((t) => refKey(t.ref) === refKey(ref))
  const moving: Tab = {
    ref,
    pinned: opts.flags?.pinned ?? existing?.pinned ?? false,
    byAssistant: opts.flags?.byAssistant ?? existing?.byAssistant ?? false,
  }
  const groups = dropEmpty(withoutTab(layout.groups, ref))
  const fresh: Group = { id: "new", tabs: [moving], active: 0, size: 100 }
  if (groups.length === 0) return normalize({ groups: [fresh] })

  let anchor = opts.of === null ? -1 : groups.findIndex((g) => g.id === opts.of)
  if (opts.of !== null && anchor < 0) anchor = 0
  const donor =
    anchor >= 0 ? anchor : groups.reduce((best, g, i) => (g.size > groups[best].size ? i : best), 0)
  const want = Math.max(1, opts.size ?? Math.floor(groups[donor].size / 2))
  let need = want
  const order = [
    donor,
    ...groups
      .map((_, i) => i)
      .filter((i) => i !== donor)
      .sort((a, b) => groups[b].size - groups[a].size),
  ]
  const shrunk = groups.map((g) => ({ ...g }))
  for (const i of order) {
    const take = Math.min(need, shrunk[i].size - 1)
    if (take <= 0) continue
    shrunk[i].size -= take
    need -= take
  }
  fresh.size = want - need
  const at =
    anchor < 0
      ? opts.side === "left"
        ? 0
        : shrunk.length
      : opts.side === "left"
        ? anchor
        : anchor + 1
  shrunk.splice(at, 0, fresh)
  return normalize({ groups: shrunk })
}

export function resize(layout: Layout, sizes: number[]): Layout {
  if (sizes.length !== layout.groups.length) return layout
  return normalize({
    groups: layout.groups.map((g, i) => ({ ...g, size: sizes[i] })),
  })
}

export function pin(layout: Layout, ref: SurfaceRef, pinned: boolean): Layout {
  const key = refKey(ref)
  return {
    groups: layout.groups.map((g) => ({
      ...g,
      tabs: g.tabs.map((t) => (refKey(t.ref) === key ? { ...t, pinned } : t)),
    })),
  }
}

/** Merges each group past `max` into its left neighbour, which keeps its active tab. */
export function fold(layout: Layout, max: number): Layout {
  const cap = Math.max(1, max)
  if (layout.groups.length <= cap) return layout
  const groups = layout.groups.slice(0, cap).map((g) => ({ ...g }))
  for (const g of layout.groups.slice(cap)) {
    const into = groups[cap - 1]
    into.tabs = [...into.tabs, ...g.tabs]
    into.size += g.size
  }
  return normalize({ groups })
}

/** Replaces the layout, folded to `max`, keeping the browser-only flags of tabs already on the stage. */
export function apply(current: Layout, next: Layout, max: number): Layout {
  const flags = new Map(listTabs(current).map((t) => [refKey(t.ref), t] as const))
  const folded = fold(normalize(next), max)
  return {
    groups: folded.groups.map((g) => ({
      ...g,
      tabs: g.tabs.map((t) => {
        const own = flags.get(refKey(t.ref))
        return own ? { ...t, pinned: own.pinned, byAssistant: own.byAssistant } : t
      }),
    })),
  }
}

const isPinned = (g: Group) => g.tabs.length > 0 && g.tabs.every((t) => t.pinned)

/** The widest group, the leftmost on a tie. */
function widest(groups: Group[]): Group | undefined {
  return groups.reduce<Group | undefined>(
    (best, g) => (!best || g.size > best.size ? g : best),
    undefined,
  )
}

/** The widest group that is not pinned, falling back to the widest group. */
export function mainGroup(layout: Layout): Group | undefined {
  return widest(layout.groups.filter((g) => !isPinned(g))) ?? widest(layout.groups)
}

/** The widest group other than main that is not pinned. */
export function sideGroup(layout: Layout): Group | undefined {
  const main = mainGroup(layout)
  return widest(layout.groups.filter((g) => g !== main && !isPinned(g)))
}
