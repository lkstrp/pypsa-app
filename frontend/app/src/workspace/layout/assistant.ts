/**
 * Pure rules for an assistant-made layout: reconcile a desired tree with the
 * present stage under the in-use, pinned and tab-cap guardrails. No store access.
 * The caller passes in what it knows about the user's interaction.
 */
import * as M from "./model"

/** A surface counts as in use this long after the last interaction in its pane. */
export const IN_USE_MS = 2000
/** Past this many tabs in a pane the oldest assistant tabs are closed. */
export const PANE_TAB_CAP = 5

export type Desired = { layout: M.Layout; continues: Record<string, M.SurfaceRef> }
export type Adds = {
  surface: M.SurfaceRef
  edge: "right" | "bottom"
  anchor: M.SurfaceRef | null
}[]
export type Guard = {
  inUse: (ref: M.SurfaceRef) => boolean
  /** What the tab cap must not close; defaults to `inUse`. Stays truthful when `inUse` is overridden. */
  isDirty?: (ref: M.SurfaceRef) => boolean
  lastPaneId: string | null
}

const shownRef = (p: M.Pane | undefined): M.SurfaceRef | undefined => p?.tabs[p.active]?.ref
const sameRef = (a: M.SurfaceRef | undefined, b: M.SurfaceRef | undefined) =>
  !!a && !!b && M.refKey(a) === M.refKey(b)

function mapPanes(node: M.Node, fn: (p: M.Pane) => M.Pane): M.Node {
  return node.type === "pane"
    ? fn(node)
    : { ...node, children: node.children.map((c) => ({ ...c, node: mapPanes(c.node, fn) })) }
}

function allIds(layout: M.Layout): Set<string> {
  const out = new Set<string>()
  const walk = (n: M.Node) => {
    out.add(n.id)
    if (n.type === "split") n.children.forEach((c) => walk(c.node))
  }
  if (layout.root) walk(layout.root)
  return out
}

function unusedId(layout: M.Layout, prefix: string): string {
  const used = allIds(layout)
  let n = 1
  while (used.has(`${prefix}${n}`)) n++
  return `${prefix}${n}`
}

/** Adds `tab` to a pane without changing what the pane shows. */
function addBackground(layout: M.Layout, tab: M.Tab, paneId: string | null | undefined): M.Layout {
  const target = (paneId && M.findPane(layout, paneId)) || M.listPanes(layout)[0]
  const keep = shownRef(target)
  const next = M.open(layout, tab.ref, target?.id, {
    pinned: tab.pinned,
    byAssistant: tab.byAssistant,
  })
  return keep ? M.activate(next, keep) : next
}

/** Puts `tab` alone in a new pane at the right of the root. */
function addPaneRight(layout: M.Layout, tab: M.Tab): M.Layout {
  const rest = M.close(layout, tab.ref)
  const fresh: M.Pane = { type: "pane", id: unusedId(rest, "p"), tabs: [tab], active: 0 }
  if (!rest.root || M.listPanes(rest).every((p) => p.tabs.length === 0)) return { root: fresh }
  return M.normalize({
    root: {
      type: "split",
      id: unusedId(rest, "s"),
      dir: "h",
      children: [
        { node: rest.root, size: 50 },
        { node: fresh, size: 50 },
      ],
    },
  })
}

/** Gives the desired tabs the flags of the tabs already on the stage; the rest are the assistant's. */
function flagged(desired: M.Layout, present: M.Layout): M.Layout {
  const known = new Map(
    M.listPanes(present).flatMap((p) => p.tabs.map((t) => [M.refKey(t.ref), t] as const)),
  )
  if (!desired.root) return desired
  return {
    root: mapPanes(desired.root, (p) => ({
      ...p,
      tabs: p.tabs.map((t) => {
        const own = known.get(M.refKey(t.ref))
        return own
          ? { ...t, pinned: own.pinned, byAssistant: own.byAssistant }
          : { ...t, pinned: false, byAssistant: true }
      }),
    })),
  }
}

/** Gives the panes that continue a present pane that pane's id, so the stage does not remount them. */
function keepIds(layout: M.Layout, keep: Map<string, string>): M.Layout {
  if (!layout.root) return layout
  const taken = new Set(keep.values())
  const used = new Set<string>(taken)
  let n = 0
  const fresh = () => {
    do n++
    while (used.has(`p${n}`))
    used.add(`p${n}`)
    return `p${n}`
  }
  const names = new Map<string, string>()
  for (const p of M.listPanes(layout)) names.set(p.id, keep.get(p.id) ?? fresh())
  return { root: mapPanes(layout.root, (p) => ({ ...p, id: names.get(p.id)! })) }
}

/** Rule 6: the present stage plus the desired new surfaces as background tabs of the last-used pane. */
function fallback(present: M.Layout, wanted: M.Layout, lastPaneId: string | null): M.Layout {
  let out = present
  for (const p of M.listPanes(wanted)) {
    for (const t of p.tabs) {
      if (!M.findTabPane(out, t.ref)) out = addBackground(out, t, lastPaneId)
    }
  }
  return out
}

export function reconcile(
  present: M.Layout,
  desired: Desired,
  guard: Guard,
): { layout: M.Layout } | { held: M.SurfaceRef[] } {
  const wanted = flagged(M.normalize(desired.layout), present)
  const presentPanes = M.listPanes(present)

  // 1. A desired pane maps to the present pane that holds its `continues` surface.
  const carriedBy = new Map<string, string>()
  for (const d of M.listPanes(wanted)) {
    const from = desired.continues[d.id]
    const pane = from && M.findTabPane(present, from)
    if (pane && !carriedBy.has(pane.id)) carriedBy.set(pane.id, d.id)
  }

  // 2. A surface in use stays shown in the pane that carries its pane on.
  const held: M.SurfaceRef[] = []
  for (const p of presentPanes) {
    const s = shownRef(p)
    if (!s || !guard.inUse(s)) continue
    const d = M.findPane(wanted, carriedBy.get(p.id) ?? "")
    if (!sameRef(shownRef(d), s)) held.push(s)
  }
  if (held.length > 0) return { held }

  const over = () => fallback(present, wanted, guard.lastPaneId)
  let W = wanted
  if (M.listPanes(W).length > M.MAX_PANES) return finish(over(), guard)

  // 3. Pinned tabs stay in the pane that carries their pane on, in the state they had.
  for (const p of presentPanes) {
    for (const t of p.tabs.filter((x) => x.pinned)) {
      const wasShown = sameRef(shownRef(p), t.ref)
      const home = M.findPane(W, carriedBy.get(p.id) ?? "")
      if (!home) {
        if (M.listPanes(W).length >= M.MAX_PANES) return finish(over(), guard)
        W = addPaneRight(W, t)
        continue
      }
      if (M.findTabPane(W, t.ref)?.id !== home.id) {
        const keep = shownRef(home)
        W = M.findTabPane(W, t.ref)
          ? M.moveTab(W, t.ref, home.id, home.tabs.length)
          : M.open(W, t.ref, home.id, { pinned: true, byAssistant: t.byAssistant })
        if (keep) W = M.activate(W, keep)
      }
      const now = M.findPane(W, home.id)
      const other = shownRef(now)
      if (!wasShown || sameRef(other, t.ref)) continue
      W = M.activate(W, t.ref)
      if (!other) continue
      if (M.listPanes(W).length >= M.MAX_PANES) return finish(over(), guard)
      W = M.splitAt(W, other, home.id, "right")
    }
  }

  // 4. Present tabs the result lacks go in, unshown.
  for (const p of presentPanes) {
    for (const t of p.tabs) {
      if (M.findTabPane(W, t.ref)) continue
      W = addBackground(W, t, carriedBy.get(p.id) ?? M.listPanes(W)[0]?.id)
    }
  }

  const keep = new Map<string, string>()
  for (const [from, to] of carriedBy) if (M.findPane(W, to)) keep.set(to, from)
  return finish(keepIds(W, keep), guard)
}

/** Rule 7. */
function finish(layout: M.Layout, guard: Guard): { layout: M.Layout } {
  return { layout: trimAssistantTabs(layout, guard.isDirty ?? guard.inUse) }
}

/** Replays the turn's adds; bringing a tab forward over a surface in use holds the whole change. */
export function replayAdds(
  present: M.Layout,
  adds: Adds,
  guard: Guard,
): { layout: M.Layout } | { held: M.SurfaceRef[] } {
  const { lastPaneId } = guard
  let out = present
  for (const add of adds) {
    const flags = { byAssistant: true }
    const panes = M.listPanes(out)
    const anchor =
      (add.anchor && M.findTabPane(out, add.anchor)) ||
      panes.find((p) => p.id === lastPaneId) ||
      panes[0]
    const home = M.findTabPane(out, add.surface)
    if (home) {
      const s = shownRef(home)
      const tab = home.tabs.find((t) => sameRef(t.ref, add.surface))
      // A surface already on the stage moves beside the anchor; a pinned one stays in its pane.
      if (anchor && !tab?.pinned && panes.length < M.MAX_PANES) {
        // Splitting it out of its own pane moves it too, unless it is that pane's only tab.
        const alone = home.id === anchor.id && home.tabs.length === 1
        const moving = sameRef(s, add.surface) && !alone
        if (moving && guard.inUse(add.surface)) return { held: [add.surface] }
        out = M.splitAt(out, add.surface, anchor.id, add.edge)
        continue
      }
      if (s && !sameRef(s, add.surface) && guard.inUse(s)) return { held: [s] }
      out = M.activate(out, add.surface)
      continue
    }
    if (!anchor) {
      out = M.open(out, add.surface, undefined, flags)
    } else if (panes.length < M.MAX_PANES) {
      out = M.splitAt(out, add.surface, anchor.id, add.edge, flags)
    } else {
      out = addBackground(out, { ref: add.surface, pinned: false, byAssistant: true }, anchor.id)
    }
  }
  return finish(out, guard)
}

export function trimAssistantTabs(
  layout: M.Layout,
  isDirty: (ref: M.SurfaceRef) => boolean,
): M.Layout {
  let out = layout
  for (const { id } of M.listPanes(layout)) {
    for (;;) {
      const p = M.findPane(out, id)
      if (!p || p.tabs.length <= PANE_TAB_CAP) break
      const victim = p.tabs.find(
        (t, i) => t.byAssistant && !t.pinned && i !== p.active && !isDirty(t.ref),
      )
      if (!victim) break
      out = M.close(out, victim.ref)
    }
  }
  return out
}
