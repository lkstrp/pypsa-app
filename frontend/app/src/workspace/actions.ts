import type { FieldPatch } from "./codec"
import type { TabDescriptor } from "./kinds"
import { rendererOf } from "./registry"
import {
  activeSlice,
  descOf,
  focusedGroup,
  inspectorOpen,
  refOf,
  useLayoutStore,
} from "./layout/store"
import { closeSurface } from "./stage/close"
import { findTabGroup } from "./layout/model"

/**
 * Open (or activate) a surface on the stage, in the group last interacted with
 * unless `groupId` says otherwise.
 */
export function openTab(
  desc: TabDescriptor,
  opts?: { groupId?: string; background?: boolean; fields?: FieldPatch },
): void {
  useLayoutStore.getState().open(desc, opts)
}

/** Bring the assistant forward on mobile, for non-hook intents. */
export function showChat(): void {
  useLayoutStore.getState().showChat()
}

/** Collapse or restore the desktop chat column, the non-hook counterpart of the key. */
export function toggleChatHidden(): void {
  useLayoutStore.getState().toggleChatHidden()
}

/** Swap the mobile view, the non-hook counterpart of the header toggle. */
export function toggleChat(): void {
  useLayoutStore.getState().toggleChat()
}

/**
 * Open a surface in a new group to the right of `of` (the focused group by default). When no
 * new group comes out of it (at the cap, or the surface is the target's only tab), it opens in
 * the target group instead.
 */
export function openInNewGroup(desc: TabDescriptor, of?: string): void {
  const s = useLayoutStore.getState()
  const before = activeSlice(s)?.history.present
  s.newGroup(refOf(desc), "right", of ?? focusedGroup(s)?.id ?? null, desc)
  const after = activeSlice(useLayoutStore.getState())?.history.present
  if (after === before) openTab(desc, { groupId: of })
}

/** Whether another group fits and the focused group has an active tab: the gate of Mod+\ and the command. */
export function canNewGroup(): boolean {
  const s = useLayoutStore.getState()
  const layout = activeSlice(s)?.history.present
  const group = focusedGroup(s)
  return !!layout && !!group?.tabs.length && layout.groups.length < s.frame.maxGroups
}

/**
 * Mod+\ and the editor command: the focused group's tab moves into a new group on its right.
 * A group with one tab opens the Project overview on the left instead, or shows it where it is.
 */
export function newGroupFromFocused(): void {
  if (!canNewGroup()) return
  const s = useLayoutStore.getState()
  const layout = activeSlice(s)!.history.present
  const group = focusedGroup(s)!
  const projectId = s.activeProjectId!
  const tab = group.tabs[group.active]
  if (group.tabs.length > 1) {
    s.newGroup(tab.ref, "right", group.id)
    return
  }
  const desc: TabDescriptor = { kind: "library", projectId }
  const ref = refOf(desc)
  if (findTabGroup(layout, ref)) {
    s.activate(ref)
    const at = findTabGroup(activeSlice(useLayoutStore.getState())!.history.present, ref)
    if (at) s.focusGroup(at.id)
  } else s.newGroup(ref, "left", null, desc)
}

/** Mod+I and the palette entry: toggle the focused tab's inspector, a no-op without sections. */
export function toggleInspector(): void {
  const s = useLayoutStore.getState()
  const group = focusedGroup(s)
  const tab = group?.tabs[group.active]
  if (!tab || !rendererOf(tab.ref.kind)?.inspector.length) return
  s.setInspector(tab.ref, !inspectorOpen(s, tab.ref))
}

/** Alt+W and the Close editor command, closing the focused group's active tab, behind the dirty confirm. */
export function closeFocusedTab(): void {
  const s = useLayoutStore.getState()
  const group = focusedGroup(s)
  const tab = group?.tabs[group.active]
  if (!tab || !s.activeProjectId) return
  closeSurface({ ref: tab.ref, desc: descOf(tab.ref, s.activeProjectId) })
}

/** Activate the previous (-1) or next (+1) tab of the focused group, wrapping, and does nothing with fewer than two tabs. */
export function switchTab(delta: -1 | 1): void {
  const s = useLayoutStore.getState()
  const group = focusedGroup(s)
  if (!group || group.tabs.length < 2) return
  const n = group.tabs.length
  s.activate(group.tabs[(group.active + delta + n) % n].ref)
}
