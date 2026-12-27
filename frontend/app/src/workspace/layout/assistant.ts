/**
 * Pure rules for an assistant-made layout: replay a turn's adds onto the present
 * stage under the pinned, dirty and tab-cap guardrails. No store access.
 * The agent fills the main and side groups and makes a group on an empty stage. Only a kind that
 * opens beside also makes one next to the focused group, see `openBeside`.
 */
import { rendererOf } from "../registry"
import * as M from "./model"

/** Past this many tabs in a group the oldest assistant tabs are closed. */
export const GROUP_TAB_CAP = 5

export type Adds = {
  surface: M.SurfaceRef
  slot: "main" | "side"
  anchor: M.SurfaceRef | null
}[]
export type Guard = {
  /** A surface with unsaved edits: never closed by the tab cap. */
  isDirty: (ref: M.SurfaceRef) => boolean
}

/** Where `openBeside` opens from, the focused group and whether one more group fits. */
export type Beside = { focused: string | null; room: boolean; max: number }

/**
 * Opens a surface next to what the user is reading, activating an open one in place. The
 * assistant uses a group whose tabs are all pinned only when every group is.
 */
export function openBeside(
  layout: M.Layout,
  ref: M.SurfaceRef,
  { focused, room, max, byAssistant }: Beside & { byAssistant: boolean },
): M.Layout {
  if (M.findTabGroup(layout, ref)) return M.activate(layout, ref)
  const at = Math.max(
    layout.groups.findIndex((g) => g.id === focused),
    0,
  )
  const here = layout.groups[at]
  const near = [layout.groups[at + 1], layout.groups[at - 1], here].filter(Boolean)
  if (near.length === 1 && room && layout.groups.length < max)
    return M.newGroup(layout, ref, { side: "right", of: here.id, max, flags: { byAssistant } })
  const free = byAssistant ? [...near, ...layout.groups].find((g) => !M.isPinned(g)) : undefined
  return M.open(layout, ref, (free ?? near[0])?.id, { byAssistant })
}

/**
 * Replays the turn's adds. `focusGroupId` is the group of the last add in the
 * returned layout, read from that layout because ids are positional.
 */
export function applyAdds(
  present: M.Layout,
  adds: Adds,
  guard: Guard,
  beside: Beside,
): { layout: M.Layout; focusGroupId: string | null } {
  let out = present
  let last: M.SurfaceRef | null = null
  for (const add of adds) {
    last = add.surface
    if (rendererOf(add.surface.kind)?.opensBeside) {
      out = openBeside(out, add.surface, { ...beside, byAssistant: true })
      continue
    }
    // A surface on the stage is activated in place, pinned or not.
    if (M.findTabGroup(out, add.surface)) {
      out = M.activate(out, add.surface)
      continue
    }
    const target =
      (add.anchor && M.findTabGroup(out, add.anchor)) ||
      (add.slot === "side" ? M.sideGroup(out) : undefined) ||
      M.mainGroup(out)
    out = M.open(out, add.surface, target?.id, { byAssistant: true })
  }
  out = trimAssistantTabs(out, guard.isDirty)
  const focus = last ? M.findTabGroup(out, last) : undefined
  return { layout: out, focusGroupId: focus?.id ?? null }
}

export function trimAssistantTabs(
  layout: M.Layout,
  isDirty: (ref: M.SurfaceRef) => boolean,
): M.Layout {
  let out = layout
  for (let i = 0; i < layout.groups.length; i++) {
    for (;;) {
      const g = out.groups[i]
      if (!g || g.tabs.length <= GROUP_TAB_CAP) break
      const victim = g.tabs.find(
        (t, j) => t.byAssistant && !t.pinned && j !== g.active && !isDirty(t.ref),
      )
      if (!victim) break
      const next = M.close(out, victim.ref)
      // The victim is never the last tab, so the close cannot empty a group.
      out = next
    }
  }
  return out
}

/**
 * Where a tab the turn opened or closed sat: its group's index, and the tabs that shared
 * that group and sat in the others then, which find the group again after indices shift.
 */
export type TurnSlot = {
  ref: M.SurfaceRef
  group: number
  mates: M.SurfaceRef[]
  others: M.SurfaceRef[]
}

/** The stored section and item of a tab, each absent at its default. */
export type SectionFields = { section?: string; item?: string }

/** A tab's section before the turn first switched it and after it last did. */
export type SectionSwitch = { ref: M.SurfaceRef; before: SectionFields; after: SectionFields }

/** What one turn did to the stage, enough to undo it without touching the user's own steps. */
export type TurnLedger = {
  /** Steps of the turn applied so far. */
  applied: number
  /** Tabs the turn opened, in the group each went into. */
  opened: TurnSlot[]
  /** Tabs the turn closed (tab cap), in the group each left. */
  closed: TurnSlot[]
  /** The tabs that were shown, before the turn first touched their group. */
  activeBefore: M.SurfaceRef[]
  /** The tabs the turn left shown, one per group whose shown tab it changed. */
  shownAfter: M.SurfaceRef[]
  /** The tabs whose section the turn switched, one entry per tab. */
  sections: SectionSwitch[]
  /** The turn's tabs its undo left as they were, absent before an undo. */
  kept?: M.SurfaceRef[]
}

/** Adds a switch to the turn's: the first `before` and the last `after` of a tab stay. */
export function mergeSwitch(switches: SectionSwitch[], next: SectionSwitch): SectionSwitch[] {
  const key = M.refKey(next.ref)
  const had = switches.find((s) => M.refKey(s.ref) === key)
  if (!had) return [...switches, next]
  return switches.map((s) => (s === had ? { ...had, after: next.after } : s))
}

type ViewState = Record<string, { fields: SectionFields }>

/** Whether the tab still shows the section the turn left. */
const showsSwitch = (viewState: ViewState, { ref, after }: SectionSwitch): boolean => {
  const state = viewState[M.refKey(ref)]
  return !!state && state.fields.section === after.section
}

/**
 * The turn's tabs that its undo leaves on the stage as they are: opened ones still in `next`,
 * and switched ones on a section picked since in `viewState`.
 */
export function keptTabs(ledger: TurnLedger, next: M.Layout, viewState: ViewState): M.SurfaceRef[] {
  const switched = ledger.sections.filter((s) => !showsSwitch(viewState, s))
  return [...ledger.opened, ...switched]
    .map(({ ref }) => ref)
    .filter((ref) => M.findTabGroup(next, ref))
}

/**
 * The view state with each switched tab put back to its `before`, where the tab still shows the
 * section the turn left. A section picked since stays.
 */
export function restoreSections<S extends { fields: SectionFields }>(
  viewState: Record<string, S>,
  switches: SectionSwitch[],
): Record<string, S> {
  let out = viewState
  for (const change of switches) {
    if (!showsSwitch(out, change)) continue
    const { ref, before } = change
    const key = M.refKey(ref)
    const state = out[key]
    const { section: _s, item: _i, ...rest } = state.fields
    const fields = {
      ...rest,
      ...(before.section !== undefined && { section: before.section }),
      ...(before.item !== undefined && { item: before.item }),
    } as S["fields"]
    out = { ...out, [key]: { ...state, fields } }
  }
  return out
}

/** Where `ref` sits in `layout`, recorded for the ledger. */
export function slotOf(layout: M.Layout, ref: M.SurfaceRef): TurnSlot {
  const key = M.refKey(ref)
  const group = groupIndex(layout, ref)
  const refs = (gs: M.Group[]) => gs.flatMap((g) => g.tabs.map((t) => t.ref))
  return {
    ref,
    group,
    mates: refs(layout.groups.filter((_, i) => i === group)).filter((r) => M.refKey(r) !== key),
    others: refs(layout.groups.filter((_, i) => i !== group)),
  }
}

function groupIndex(layout: M.Layout, ref: M.SurfaceRef): number {
  const key = M.refKey(ref)
  return layout.groups.findIndex((g) => g.tabs.some((t) => M.refKey(t.ref) === key))
}

/** The index of the group holding one of the slot's mates, or -1. */
function matesGroup(layout: M.Layout, slot: TurnSlot): number {
  for (const mate of slot.mates) {
    const at = groupIndex(layout, mate)
    if (at >= 0) return at
  }
  return -1
}

/**
 * Whether a tab still sits in the group the slot recorded. It does when its group holds a mate.
 * It moved when its group holds a tab from another group then. With neither, it stayed unless
 * a mate sits in a group with no such tab, which means the mates kept together and the tab left.
 */
function inPlace(layout: M.Layout, slot: TurnSlot, at: number): boolean {
  const mates = slot.mates.map((r) => groupIndex(layout, r)).filter((i) => i >= 0)
  if (mates.includes(at)) return true
  const others = new Set(slot.others.map(M.refKey))
  const holdsOther = (i: number) =>
    layout.groups[i]?.tabs.some((t) => others.has(M.refKey(t.ref))) ?? false
  if (holdsOther(at)) return false
  return !mates.some((i) => !holdsOther(i))
}

/**
 * Inverts a turn on the present stage. A tab the user pinned or moved to
 * another group stays, and so does everything the ledger does not name.
 */
export function revertTurn(present: M.Layout, ledger: TurnLedger): M.Layout {
  let out = present
  // Positions are read from the present stage, since a close can drop a group and shift the indices after it.
  for (const slot of ledger.opened) {
    const at = groupIndex(present, slot.ref)
    const tab = present.groups[at]?.tabs.find((t) => M.refKey(t.ref) === M.refKey(slot.ref))
    if (tab && !tab.pinned && inPlace(present, slot, at)) out = M.close(out, slot.ref)
  }
  for (const slot of ledger.closed) {
    if (M.findTabGroup(out, slot.ref)) continue
    const beside = matesGroup(out, slot)
    const target = out.groups[beside >= 0 ? beside : slot.group] ?? M.mainGroup(out)
    out = M.open(out, slot.ref, target?.id, { byAssistant: true })
  }
  // Only where the group still shows what the turn left there, or the revert closed the shown
  // tab, so a tab the user picked since stays shown.
  const turnShown = new Set([
    ...ledger.shownAfter.map(M.refKey),
    ...ledger.opened
      .filter((slot) => M.findTabGroup(present, slot.ref) && !M.findTabGroup(out, slot.ref))
      .map((slot) => M.refKey(slot.ref)),
  ])
  for (const ref of ledger.activeBefore) {
    const group = M.findTabGroup(out, ref)
    if (!group) continue
    const before = M.findGroup(present, group.id)
    const was = before?.tabs[before.active]?.ref
    if (!was || turnShown.has(M.refKey(was))) out = M.activate(out, ref)
  }
  return out
}

/**
 * Opens and closes tabs on a snapshot to match a change made to the present. An opened tab goes
 * into the group with the same id when the snapshot has one, else the main group.
 */
export function carryTabs(
  layout: M.Layout,
  opened: { tab: M.Tab; groupId: string }[],
  closed: M.SurfaceRef[],
): M.Layout {
  let out = closed.reduce((l, ref) => M.close(l, ref), layout)
  for (const { tab, groupId } of opened) {
    if (M.findTabGroup(out, tab.ref)) continue
    const target = M.findGroup(out, groupId) ?? M.mainGroup(out)
    const shown = target?.tabs[target.active]?.ref
    out = M.open(out, tab.ref, target?.id, { pinned: tab.pinned, byAssistant: tab.byAssistant })
    if (shown) out = M.activate(out, shown)
  }
  return out
}

/** The tabs `to` has that `from` lacks, with their group ids, and the refs `from` has that `to` lacks. */
export function tabDiff(from: M.Layout, to: M.Layout) {
  const had = new Set(M.listTabs(from).map((t) => M.refKey(t.ref)))
  const has = new Set(M.listTabs(to).map((t) => M.refKey(t.ref)))
  return {
    opened: to.groups.flatMap((g) =>
      g.tabs.filter((t) => !had.has(M.refKey(t.ref))).map((tab) => ({ tab, groupId: g.id })),
    ),
    closed: M.listTabs(from)
      .filter((t) => !has.has(M.refKey(t.ref)))
      .map((t) => t.ref),
  }
}
