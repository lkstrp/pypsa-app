/** The window rule fed from the stores, deriving what closes on each read instead of storing it. */
import { useCallback, useEffect, useSyncExternalStore } from "react"
import { useShellStore } from "@/shell/store"
import { isMobileViewport } from "@/lib/hooks/use-mobile"
import { SHELL } from "@/lib/shell-dimensions"
import { refKey, type SurfaceRef } from "./layout/model"
import { activeSlice, focusedGroup, inspectorOpen, useLayoutStore } from "./layout/store"
import { rendererOf } from "./registry"
import { clampChatShare, resolve, roomForGroup, type Panel } from "./window-rule"

const NOTHING: readonly Panel[] = []

/** The stores and the focused tab, or null where the window closes nothing. */
function fitted() {
  const s = useLayoutStore.getState()
  const layout = activeSlice(s)?.history.present
  const group = focusedGroup(s)
  const tab = group?.tabs[group.active]
  // No tab covers the pending and the empty stage.
  if (isMobileViewport() || s.chatOnly || !layout || !tab) return null
  return { s, tab, groups: layout.groups.length }
}

function chatShareOf(s: ReturnType<typeof useLayoutStore.getState>): number {
  const stored = (s.frame.sizes["workspace-split"] as { assistant?: unknown } | undefined)
    ?.assistant
  return Number.isFinite(stored) ? (stored as number) / 100 : SHELL.chatDefault
}

/** Whether the window has room for one more group, never on a phone or in chat-only mode. */
export function hasRoomBeside(): boolean {
  const s = useLayoutStore.getState()
  const layout = activeSlice(s)?.history.present
  if (isMobileViewport() || s.chatOnly || !layout) return false
  if (layout.groups.length >= s.frame.maxGroups) return false
  return roomForGroup({
    width: window.innerWidth,
    chatShare: chatShareOf(s),
    groups: Math.max(layout.groups.length, 1), // An empty stage gets its first group without asking.
    chat: !s.frame.chatHidden,
  })
}

export function windowFit(): { closedByWindow: readonly Panel[] } {
  const fit = fitted()
  if (!fit) return { closedByWindow: NOTHING }
  const { s, tab, groups } = fit
  const { closedByWindow } = resolve({
    width: window.innerWidth,
    chatShare: chatShareOf(s),
    groups,
    want: {
      view: !!useShellStore.getState().views[s.activeProjectId!],
      inspector: !!rendererOf(tab.ref.kind)?.inspector.length && inspectorOpen(s, tab.ref),
      chat: !s.frame.chatHidden,
    },
  })
  return { closedByWindow }
}

/** The share a drag may leave the chat with, null when the chat fits at none. */
export function clampDraggedShare(share: number): number | null {
  const fit = fitted()
  return fit ? clampChatShare(share, window.innerWidth, fit.groups) : share
}

function subscribe(onChange: () => void) {
  window.addEventListener("resize", onChange)
  const offLayout = useLayoutStore.subscribe(onChange)
  const offShell = useShellStore.subscribe(onChange)
  return () => {
    window.removeEventListener("resize", onChange)
    offLayout()
    offShell()
  }
}

export function useClosedByWindow(panel: Panel): boolean {
  return useSyncExternalStore(
    subscribe,
    useCallback(() => windowFit().closedByWindow.includes(panel), [panel]),
  )
}

/** How a group shows a surface's inspector: beside its content, over it, or not at all. */
export function useInspectorShowing(
  groupId: string,
  ref: SurfaceRef | undefined,
): "beside" | "floating" | null {
  const closed = useClosedByWindow("inspector")
  return useLayoutStore((s) => {
    if (!ref || focusedGroup(s)?.id !== groupId || !inspectorOpen(s, ref)) return null
    if (!closed) return "beside"
    return s.floating.inspector === refKey(ref) ? "floating" : null
  })
}

/** Forget a panel was opened over the content once the window has room for it again. */
export function useClearFloating(): void {
  const chatClosed = useClosedByWindow("chat")
  const inspectorClosed = useClosedByWindow("inspector")
  const floating = useLayoutStore((s) => s.floating)
  const focused = useLayoutStore((s) => {
    const group = focusedGroup(s)
    return group && refKey(group.tabs[group.active].ref)
  })
  useEffect(() => {
    const { setFloating } = useLayoutStore.getState()
    if (!chatClosed && floating.chat) setFloating({ chat: false })
    // Another tab may want no inspector, which says nothing about the room for this one.
    if (!inspectorClosed && floating.inspector && floating.inspector === focused)
      setFloating({ inspector: null })
  }, [chatClosed, inspectorClosed, floating, focused])
}
