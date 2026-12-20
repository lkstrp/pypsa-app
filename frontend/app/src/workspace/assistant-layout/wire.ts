import type { LayoutNode, StageNode, StageSurface } from "@/lib/api/types"
import { KINDS, kindOf, type TabDescriptor } from "../kinds"
import { fromTree, type TreeNode } from "../layout/legacy"
import * as M from "../layout/model"
import { singleDescriptor, surfaceId } from "../surface-id"
import { descOf, focusedGroup, refOf, useLayoutStore } from "../layout/store"

/** The id the wire carries for a surface, the descriptor's own and not the URL-encoded one. */
function wireId(desc: TabDescriptor): string {
  return desc.kind === "compare" ? kindOf(desc).encodeId(desc) : surfaceId(desc)
}

function descriptorOf(kind: string, id: string, projectId: string): TabDescriptor | null {
  if (kind !== "compare") return singleDescriptor(kind, id, projectId)
  return KINDS.compare.decodeId(id, projectId)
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
function keepTabs(group: M.Group, ok: (t: M.Tab) => boolean): M.Group {
  const tabs = group.tabs.filter(ok)
  const at = tabs.indexOf(group.tabs[group.active])
  return {
    ...group,
    tabs,
    active: at >= 0 ? at : Math.min(group.active, Math.max(tabs.length - 1, 0)),
  }
}

/** The most tabs the API accepts on one stage. */
const MAX_WIRE_TABS = 50

/**
 * Cuts the groups to `limit` tabs in all. Each group keeps its shown tab first,
 * then the others fill what is left in layout order, so no group goes empty.
 */
function capTabs(groups: M.Group[], limit: number): M.Group[] {
  let spare = Math.max(limit - groups.length, 0)
  const keep = groups.map((g) => new Set([g.tabs[g.active]]))
  groups.forEach((g, i) => {
    for (const t of g.tabs) {
      if (spare === 0) break
      if (!keep[i].has(t)) {
        keep[i].add(t)
        spare--
      }
    }
  })
  return groups.map((g, i) => {
    const tabs = g.tabs.filter((t) => keep[i].has(t))
    return { ...g, tabs, active: tabs.indexOf(g.tabs[g.active]) }
  })
}

/**
 * The layout as the wire's stage tree: a pane, or a horizontal split of one pane per group.
 * `focused` is the 1-based position of `focusGroupId`. Tabs that do not resolve are left
 * out, along with the groups that empties. Past 50 tabs the stage is cut, see `capTabs`.
 */
export function toWireStage(
  layout: M.Layout,
  projectId: string,
  focusGroupId: string | undefined,
): { stage: StageNode | null; focused: number | null } {
  const shown = layout.groups
    .map((g) => ({
      id: g.id,
      group: keepTabs(g, (t) => toWireSurface(t.ref, projectId) !== null),
    }))
    .filter((e) => e.group.tabs.length > 0)
  const total = shown.reduce((n, e) => n + e.group.tabs.length, 0)
  const all = shown.map((e) => e.group)
  const capped = total > MAX_WIRE_TABS ? capTabs(all, MAX_WIRE_TABS) : all
  if (capped.length === 0) return { stage: null, focused: null }
  const sizes = M.normalize({ groups: capped }).groups.map((g) => g.size)
  const toPane = (g: M.Group): StageNode => ({
    type: "pane",
    active: g.active,
    tabs: g.tabs.map((t) => ({
      ...toWireSurface(t.ref, projectId)!,
      pinned: t.pinned,
      by_assistant: t.byAssistant,
    })),
  })
  const stage: StageNode =
    capped.length === 1
      ? toPane(capped[0])
      : {
          type: "split",
          dir: "h",
          children: capped.map((g, i) => ({ size: sizes[i], node: toPane(g) })),
        }
  const index = shown.findIndex((e) => e.id === focusGroupId)
  return { stage, focused: index < 0 ? null : index + 1 }
}

/**
 * A wire layout as a group layout: any tree flattens through `fromTree`. A tab that
 * maps to no surface is dropped and `onUnmappable` hears its kind; a surface named twice
 * keeps its first tab.
 */
export function fromWireLayout(
  node: LayoutNode,
  projectId: string,
  onUnmappable?: (kind: string) => void,
): M.Layout {
  const build = (w: LayoutNode): TreeNode => {
    if (w.type === "split")
      return {
        type: "split",
        id: "",
        dir: w.dir,
        children: w.children.map((c) => ({
          size: c.size,
          node: build(c.node),
        })),
      }
    const tabs: M.Tab[] = []
    let active = 0
    w.tabs.forEach((s, i) => {
      const ref = fromWireSurface(s, projectId)
      if (!ref) {
        onUnmappable?.(s.kind)
        return
      }
      const seen = tabs.findIndex((t) => M.refKey(t.ref) === M.refKey(ref))
      if (i === w.active) active = seen >= 0 ? seen : tabs.length
      if (seen < 0) tabs.push({ ref, pinned: false, byAssistant: false })
    })
    return { type: "pane", id: "", tabs, active }
  }
  return fromTree(build(node))
}

/** The report the focused group shows, which Add to report offers first. */
export function focusedReportId(projectId: string): string | null {
  const state = useLayoutStore.getState()
  const group = focusedGroup({
    projects: state.projects,
    activeProjectId: projectId,
  })
  const ref = group?.tabs[group.active]?.ref
  const desc = ref ? descOf(ref, projectId) : null
  return desc?.kind === "report" ? desc.reportId : null
}
