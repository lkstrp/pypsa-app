import type { LayoutNode, StageNode, StageSurface } from "@/lib/api/types"
import type { TabDescriptor } from "../kinds"
import * as M from "../layout/model"
import { descOf, focusedPane, refOf, useLayoutStore } from "../layout/store"

/** The id the wire carries for a surface, the descriptor's own and not the URL-encoded one. */
function wireId(desc: TabDescriptor): string {
  switch (desc.kind) {
    case "report":
      return desc.reportId
    case "network":
      return desc.path
    case "run":
      return desc.runId
    case "inputs":
      return desc.run
    case "map":
      return desc.mapId
    case "home":
    case "library":
    case "activity":
      return ""
  }
}

function descriptorOf(kind: string, id: string, projectId: string): TabDescriptor | null {
  switch (kind) {
    case "report":
      return { kind, reportId: id, projectId }
    case "network":
      return { kind, path: id, projectId }
    case "run":
      return { kind, runId: id, projectId }
    case "inputs":
      return { kind, run: id, projectId }
    case "map":
      return { kind, mapId: id, projectId }
    case "home":
    case "library":
    case "activity":
      return { kind, projectId }
    default:
      return null
  }
}

export function toWireSurface(ref: M.SurfaceRef, projectId: string): StageSurface | null {
  const desc = descOf(ref, projectId)
  return desc ? { kind: desc.kind, id: wireId(desc) } : null
}

/** Goes through the renderer's descriptor and `refOf`, so paths come out encoded. */
export function fromWireSurface(s: StageSurface, projectId: string): M.SurfaceRef | null {
  const desc = descriptorOf(s.kind, s.id, projectId)
  if (!desc) return null
  const ref = refOf(desc)
  // An id the renderer refuses to decode is no surface.
  return descOf(ref, projectId) ? ref : null
}

/** Keeps the tabs `ok` accepts, and the active tab when it survives. */
function keepTabs(pane: M.Pane, ok: (t: M.Tab) => boolean): M.Pane {
  const tabs = pane.tabs.filter(ok)
  const at = tabs.indexOf(pane.tabs[pane.active])
  return {
    ...pane,
    tabs,
    active: at >= 0 ? at : Math.min(pane.active, Math.max(tabs.length - 1, 0)),
  }
}

/** The most tabs the API accepts on one stage. */
const MAX_WIRE_TABS = 50

/**
 * Cuts the panes to `limit` tabs in all. Each pane keeps its shown tab first,
 * then the others fill what is left in layout order, so no pane goes empty.
 */
function capTabs(node: M.Node, limit: number): M.Node {
  const panes = M.listPanes({ root: node })
  let spare = Math.max(limit - panes.length, 0)
  const keep = new Map<string, Set<M.Tab>>()
  for (const p of panes) keep.set(p.id, new Set([p.tabs[p.active]]))
  for (const p of panes)
    for (const t of p.tabs) {
      if (spare === 0) break
      if (!keep.get(p.id)!.has(t)) {
        keep.get(p.id)!.add(t)
        spare--
      }
    }
  const cut = (n: M.Node): M.Node => {
    if (n.type === "split")
      return { ...n, children: n.children.map((c) => ({ ...c, node: cut(c.node) })) }
    const kept = keep.get(n.id)!
    const tabs = n.tabs.filter((t) => kept.has(t))
    return { ...n, tabs, active: tabs.indexOf(n.tabs[n.active]) }
  }
  return cut(node)
}

/**
 * The layout as the wire's stage tree, with `focused` the 1-based position of
 * `focusPaneId`. Tabs that do not resolve are left out, and `normalize`
 * drops the panes that empties. Past 50 tabs the stage is cut, see `capTabs`.
 */
export function toWireStage(
  layout: M.Layout,
  projectId: string,
  focusPaneId: string | undefined,
): { stage: StageNode | null; focused: number | null } {
  const resolved = (node: M.Node): M.Node =>
    node.type === "pane"
      ? keepTabs(node, (t) => toWireSurface(t.ref, projectId) !== null)
      : { ...node, children: node.children.map((c) => ({ ...c, node: resolved(c.node) })) }
  const full = layout.root ? M.normalize({ root: resolved(layout.root) }).root : null
  const total = full ? M.listPanes({ root: full }).reduce((n, p) => n + p.tabs.length, 0) : 0
  const root = full && total > MAX_WIRE_TABS ? capTabs(full, MAX_WIRE_TABS) : full
  const panes = root ? M.listPanes({ root }) : []
  if (!root || panes.every((p) => p.tabs.length === 0)) return { stage: null, focused: null }
  const toNode = (node: M.Node): StageNode =>
    node.type === "pane"
      ? {
          type: "pane",
          active: node.active,
          tabs: node.tabs.map((t) => ({
            ...toWireSurface(t.ref, projectId)!,
            pinned: t.pinned,
            by_assistant: t.byAssistant,
          })),
        }
      : {
          type: "split",
          dir: node.dir,
          children: node.children.map((c) => ({ size: c.size, node: toNode(c.node) })),
        }
  const index = panes.findIndex((p) => p.id === focusPaneId)
  return { stage: toNode(root), focused: index < 0 ? null : index + 1 }
}

/**
 * A desired wire layout as a layout model with fresh ids. `continues` maps a
 * pane id to the surface of the context pane it carries on. `onUnmappable`
 * hears the kind of each tab dropped for mapping to no surface.
 */
export function fromWireLayout(
  node: LayoutNode,
  projectId: string,
  onUnmappable?: (kind: string) => void,
): { layout: M.Layout; continues: Record<string, M.SurfaceRef> } {
  // Each pane gets a provisional unique id, so its `continues` survives `normalize`.
  const carried = new Map<string, M.SurfaceRef>()
  let n = 0
  const build = (w: LayoutNode): M.Node => {
    if (w.type === "split")
      return {
        type: "split",
        id: "",
        dir: w.dir,
        children: w.children.map((c) => ({ size: c.size, node: build(c.node) })),
      }
    const id = `t${++n}`
    const tabs: M.Tab[] = []
    let active = 0
    w.tabs.forEach((s, i) => {
      const ref = fromWireSurface(s, projectId)
      if (!ref) {
        onUnmappable?.(s.kind)
        return
      }
      // A surface named twice keeps its first tab, so `active` indexes the kept list.
      const seen = tabs.findIndex((t) => M.refKey(t.ref) === M.refKey(ref))
      if (i === w.active) active = seen >= 0 ? seen : tabs.length
      if (seen < 0) tabs.push({ ref, pinned: false, byAssistant: false })
    })
    const from = w.continues ? fromWireSurface(w.continues, projectId) : null
    if (from) carried.set(id, from)
    return { type: "pane", id, tabs, active }
  }
  const normalized = M.normalize({ root: build(node) })
  const layout = M.reid(normalized)
  // `reid` numbers panes in document order, the order `listPanes` walks.
  const continues: Record<string, M.SurfaceRef> = {}
  const fresh = M.listPanes(layout)
  M.listPanes(normalized).forEach((p, i) => {
    const from = carried.get(p.id)
    if (from) continues[fresh[i].id] = from
  })
  return { layout, continues }
}

/** The report the focused pane shows, which Add to report offers first. */
export function focusedReportId(projectId: string): string | null {
  const state = useLayoutStore.getState()
  const pane = focusedPane({ projects: state.projects, activeProjectId: projectId })
  const ref = pane?.tabs[pane.active]?.ref
  const desc = ref ? descOf(ref, projectId) : null
  return desc?.kind === "report" ? desc.reportId : null
}
