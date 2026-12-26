import { useShellStore } from "@/shell/store"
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
import { openBeside } from "./layout/assistant"
import { findTabGroup, refKey } from "./layout/model"
import { closeSurface } from "./stage/close"
import { hasRoomBeside, windowFit } from "./window-fit"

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

/** Open (or activate) an item next to what the user is reading and focus it, see `openBeside`. */
export function openItemTab(desc: TabDescriptor): void {
  const s = useLayoutStore.getState()
  const present = activeSlice(s)?.history.present
  if (!present) return
  const ref = refOf(desc)
  const focused = focusedGroup(s)?.id ?? null
  const next = openBeside(present, ref, {
    focused,
    room: hasRoomBeside(),
    max: s.frame.maxGroups,
    byAssistant: false,
  })
  // Written through the store's own actions, which focus the tab and record it as recent.
  if (present.groups.length && next.groups.length > present.groups.length)
    s.newGroup(ref, "right", focused, desc)
  else openTab(desc, { groupId: findTabGroup(next, ref)!.id })
}

/** Open the Explorer view of a project, beside the rail or in the sheet below `md`. */
export function openExplorer(projectId: string, mobile = false): void {
  const shell = useShellStore.getState()
  if (mobile) shell.setSheetView("explorer")
  else shell.openView(projectId, "explorer")
}

/** Bring the assistant forward on mobile, for non-hook intents. */
export function showChat(): void {
  useLayoutStore.getState().showChat()
  floatClosedChat()
}

function chatClosedByWindow(): boolean {
  return windowFit().closedByWindow.includes("chat")
}

function floatClosedChat(): void {
  if (chatClosedByWindow()) useLayoutStore.getState().setFloating({ chat: true })
}

/** Hide, show or float the desktop chat column. */
export function toggleChatHidden(): void {
  const s = useLayoutStore.getState()
  // Closing a floating chat is not hiding it, so it returns when there is room.
  if (s.floating.chat) return s.setFloating({ chat: false })
  if (!s.frame.chatHidden && !chatClosedByWindow()) return s.setChatHidden(true)
  s.setChatHidden(false)
  floatClosedChat()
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

/** Gate of Mod+\ and the command, where only a split needs a free group. */
export function canNewGroup(): boolean {
  const s = useLayoutStore.getState()
  const layout = activeSlice(s)?.history.present
  const group = focusedGroup(s)
  if (!layout || !group?.tabs.length) return false
  return group.tabs.length === 1 || layout.groups.length < s.frame.maxGroups
}

/** Move the focused tab into a new group on its right, or open the Explorer from a lone tab. */
export function newGroupFromFocused(): void {
  if (!canNewGroup()) return
  const s = useLayoutStore.getState()
  const group = focusedGroup(s)!
  if (group.tabs.length > 1) s.newGroup(group.tabs[group.active].ref, "right", group.id)
  else openExplorer(s.activeProjectId!)
}

/** The focused tab when its kind has inspector sections. */
function inspectable() {
  const group = focusedGroup(useLayoutStore.getState())
  const tab = group?.tabs[group.active]
  return tab && rendererOf(tab.ref.kind)?.inspector.length ? tab : undefined
}

/** Open the focused tab's inspector, over the content when the window has no room beside it. */
export function showInspector(): void {
  const tab = inspectable()
  if (!tab) return
  useLayoutStore.getState().setInspector(tab.ref, true)
  if (windowFit().closedByWindow.includes("inspector"))
    useLayoutStore.getState().setFloating({ inspector: refKey(tab.ref) })
}

/** Toggle the focused tab's inspector, a no-op without sections. */
export function toggleInspector(): void {
  const tab = inspectable()
  if (!tab) return
  const s = useLayoutStore.getState()
  if (!inspectorOpen(s, tab.ref)) return showInspector()
  // The tab keeps its flag, so the panel returns when there is room.
  if (s.floating.inspector === refKey(tab.ref)) s.setFloating({ inspector: null })
  else if (windowFit().closedByWindow.includes("inspector")) showInspector()
  else s.setInspector(tab.ref, false)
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
