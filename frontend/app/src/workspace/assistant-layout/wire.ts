import type { StageNode, StagePane, StageSurface } from "@/lib/api/types"
import { KINDS, kindOf, type TabDescriptor } from "../kinds"
import * as M from "../layout/model"
import { singleDescriptor, surfaceId } from "../surface-id"
import { descOf, focusedGroup, refOf, useLayoutStore } from "../layout/store"

/** The id the wire carries for a surface, the descriptor's own and not the URL-encoded one. */
function wireId(desc: TabDescriptor): string {
  return desc.kind === "compare" ? kindOf(desc).encodeId(desc) : surfaceId(desc)
}

/** The descriptor of a wire surface, null for a kind or a compare id that does not resolve. */
export function descriptorOf(kind: string, id: string, projectId: string): TabDescriptor | null {
  if (kind !== "compare") return singleDescriptor(kind, id, projectId)
  return KINDS.compare.decodeId(id, projectId)
}

/** Longest tab id sent to the server. */
const MAX_WIRE_ID = 1024

export function toWireSurface(ref: M.SurfaceRef, projectId: string): StageSurface | null {
  const desc = descOf(ref, projectId)
  if (!desc) return null
  const id = wireId(desc)
  return id.length > MAX_WIRE_ID ? null : { kind: desc.kind, id }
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

/** The section and item a surface reports, read per surface. */
export type ViewReader = (ref: M.SurfaceRef) => { section?: string; item?: string }

/**
 * The layout as the wire's stage tree: a pane, or a horizontal split of one pane per group.
 * `focused` is the 1-based position of `focusGroupId`. Tabs that do not resolve are left
 * out, along with the groups that empties. Past 50 tabs the stage is cut, see `capTabs`.
 * `view` supplies the section and item: every tab carries its section, a group's shown tab its item.
 */
export function toWireStage(
  layout: M.Layout,
  projectId: string,
  focusGroupId: string | undefined,
  view: ViewReader,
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
  const toPane = (g: M.Group): StagePane => ({
    type: "pane",
    active: g.active,
    tabs: g.tabs.map((t, i) => {
      const { section, item } = view(t.ref)
      return {
        ...toWireSurface(t.ref, projectId)!,
        pinned: t.pinned,
        by_assistant: t.byAssistant,
        ...(section !== undefined && { section }),
        ...(item !== undefined && i === g.active && { item }),
      }
    }),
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
