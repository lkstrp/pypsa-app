/** The assistant column and the stage in one resizable group, swapping one at a time below md. */
import {
  Activity,
  Suspense,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react"
import { useGroupRef, usePanelRef } from "react-resizable-panels"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
  type Layout,
} from "@/components/ui/resizable"
import { ShellCard } from "@/components/ui/shell-card"
import { Spinner } from "@/components/ui/spinner"
import { Surface } from "@/components/ui/surface"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { SHELL } from "@/lib/shell-dimensions"
import { useShortcut } from "@/lib/shortcuts/dispatch"
import { cn } from "@/lib/utils"
import { useLayoutStore } from "./layout/store"
import { TabWatchers } from "./TabWatchers"
import { useGroupCap } from "./use-group-cap"
import { clampDraggedShare, useClearFloating, useClosedByWindow, windowFit } from "./window-fit"
import { closeFocusedTab, newGroupFromFocused, switchTab, toggleChatHidden } from "./actions"

/** The split's key in the frame's per-surface sizes. */
const SURFACE = "workspace-split"
// Rounded, as 0.28 * 100 is not 28 in floats.
const CHAT_DEFAULT = Math.round(SHELL.chatDefault * 100)
const DEFAULT_SPLIT: Layout = {
  assistant: CHAT_DEFAULT,
  "editor-area": 100 - CHAT_DEFAULT,
}
const HIDDEN_SPLIT: Layout = { assistant: 0, "editor-area": 100 }

export function WorkspaceFrame({
  assistant,
  chatOnly = false,
  children,
}: {
  assistant?: ReactNode
  /** The assistant alone, full width, no stage panel and no handle. */
  chatOnly?: boolean
  children: ReactNode
}) {
  useGroupCap()
  useClearFloating()
  const isMobile = useIsMobile()
  useShortcut("group.new", newGroupFromFocused, !isMobile)
  useShortcut("tab.close", closeFocusedTab)
  useShortcut("tab.prev", () => switchTab(-1))
  useShortcut("tab.next", () => switchTab(1))
  const mobileChat = useLayoutStore((s) => s.frame.mobileView === "chat")
  const chatHidden = useLayoutStore((s) => s.frame.chatHidden)
  // Not useChatShowing: a desktop column collapsed by chatHidden keeps its live stream running.
  const chatMounted = !isMobile || mobileChat || chatOnly
  const closedByWindow = useClosedByWindow("chat")
  const floating = useLayoutStore((s) => s.floating.chat)
  const split = useLayoutStore((s) => s.frame.sizes[SURFACE]) as Layout | undefined
  // Chat-only and anything below md ignore both.
  const collapsed = (chatHidden || closedByWindow) && !chatOnly && !isMobile
  const closed = closedByWindow && !chatOnly && !isMobile
  const floats = closed && floating
  // Read once at mount, the group keeps its own layout afterwards.
  const [layout] = useState(() => {
    const { frame } = useLayoutStore.getState()
    if (collapsed) return HIDDEN_SPLIT
    return frame.sizes[SURFACE] as Layout | undefined
  })

  // The live width, which a drag changes before the release records it in chatHidden.
  const [zeroWidth, setZeroWidth] = useState(collapsed)
  const paintsNothing = zeroWidth && !chatOnly && !isMobile

  // One tree for every layout so a layout change never remounts the column or the stage.
  // A hidden pane is an Activity, which closes its effects (the live stream) but keeps state and DOM.
  const groupRef = useGroupRef()
  const panelRef = usePanelRef()
  const groupElement = useRef<HTMLDivElement>(null)
  const groupWidth = useRef(0)
  const syncStore = useRef(!isMobile)
  syncStore.current = !isMobile
  const wasChatOnly = useRef(chatOnly)
  // Leaving chat-only brings the stage back beside the column at the saved split. The group
  // still holds one panel when this renders, so the split waits for the editor panel to register.
  const applySplit = useRef(false)
  useEffect(() => {
    if (wasChatOnly.current && !chatOnly) applySplit.current = true
    wasChatOnly.current = chatOnly
  }, [chatOnly])

  const showSavedSplit = () => {
    const saved = useLayoutStore.getState().frame.sizes[SURFACE] as Layout | undefined
    // The library collapses a share under half its minimum instead of clamping it.
    const width = groupElement.current?.offsetWidth ?? 0
    const least = width > 0 ? (SHELL.chatMin / width) * 100 : 0
    const share = Math.max((saved ?? DEFAULT_SPLIT).assistant, least)
    groupRef.current?.setLayout({ assistant: share, "editor-area": 100 - share })
  }

  // The library keeps a share it clamped or collapsed on a narrow group, so ask again per width,
  // not on a drag.
  const onStageResize = () => {
    const width = groupElement.current?.offsetWidth ?? 0
    if (width === groupWidth.current) return
    groupWidth.current = width
    if (collapsed || chatOnly || isMobile || !panelRef.current) return
    showSavedSplit()
  }

  // A drag that collapses the panel comes back through onLayoutChanged.
  // A column coming back from a hidden Activity keeps its handle before the group
  // registers it again, and the handle throws until then, so the sync waits for the layout.
  const syncPending = useRef(false)
  const syncCollapse = useRef(() => {})
  syncCollapse.current = () => {
    const panel = panelRef.current
    const group = groupRef.current
    syncPending.current = false
    if (!panel || !group || applySplit.current) return
    if (!("assistant" in group.getLayout())) {
      syncPending.current = true
      return
    }
    if (collapsed) {
      if (!panel.isCollapsed()) panel.collapse()
    } else if (panel.isCollapsed() && !chatOnly) {
      showSavedSplit()
    }
  }
  useEffect(() => syncCollapse.current(), [collapsed, chatOnly])

  /** Record a split the user dragged to. */
  const saveSplit = (l: Layout) => {
    const store = useLayoutStore.getState()
    // Below md the column is never a collapsed panel, so the preference stays as it is.
    if (l.assistant === 0) {
      if (syncStore.current) store.setChatHidden(true)
      return
    }
    const share = clampDraggedShare(l.assistant / 100)
    if (share === null) {
      // No room beside the content even at its narrowest, so it opens over it.
      store.setChatHidden(false)
      store.setFloating({ chat: true })
      panelRef.current?.collapse()
      return
    }
    const lowered = share < l.assistant / 100
    const next = lowered ? { assistant: share * 100, "editor-area": 100 - share * 100 } : l
    store.setSizes(SURFACE, next)
    if (syncStore.current) store.setChatHidden(false)
    if (lowered) groupRef.current?.setLayout(next)
  }

  const editorVisible = !assistant || !(isMobile && chatMounted)

  return (
    <>
      <TabWatchers />
      {/* Always present, so opening the chat over the content never remounts the column. */}
      <div
        className="relative flex min-h-0 flex-1 flex-col"
        style={
          {
            "--chat-float-width": `max(${SHELL.chatMin}px, min(${SHELL.chatMax * 100}%, ${split?.assistant ?? CHAT_DEFAULT}%))`,
          } as CSSProperties
        }
      >
        {closed && assistant && (
          <button
            type="button"
            aria-label={floats ? "Hide chat" : "Show chat"}
            onClick={toggleChatHidden}
            className={cn(
              "absolute top-1/2 flex h-12 w-(--stage-gap) -translate-y-1/2 cursor-pointer justify-center",
              floats ? "left-(--chat-float-width) z-overlay" : "-left-(--stage-gap) z-raised",
            )}
          >
            <Surface variant="grip" render={<span />} className="h-full w-1.5" />
          </button>
        )}
        <ResizablePanelGroup
          groupRef={groupRef}
          elementRef={groupElement}
          orientation="horizontal"
          // With the chat hidden, the handle lies in the gap beside the rail instead of adding its own.
          // Not on a drag shut before its release: a wider group would move the snap point under the pointer.
          // The `!` beats the library's inline `width: 100%`.
          className={cn(
            "min-h-0 flex-1 overflow-card!",
            collapsed && zeroWidth && "-ml-(--stage-gap) w-auto!",
          )}
          defaultLayout={layout}
          onLayoutChange={(l) => {
            if ("assistant" in l) setZeroWidth(l.assistant === 0)
            if (syncPending.current && "assistant" in l) syncCollapse.current()
          }}
          onLayoutChanged={(l, meta) => {
            // A lone panel's 100% layout must not overwrite the saved split.
            if (!("editor-area" in l && "assistant" in l)) return
            const store = useLayoutStore.getState()
            // Applied only once the group reports, or its restored two-panel layout overrides the split.
            if (applySplit.current) {
              applySplit.current = false
              // Chat-only cannot show or clear chatHidden, so leaving it always shows the column.
              if (syncStore.current) store.setChatHidden(false)
              showSavedSplit()
              // The split would reopen a chat the window closes for the first tab.
              if (windowFit().closedByWindow.includes("chat")) panelRef.current?.collapse()
              return
            }
            // The library reports a double-click reset like a clamp, so only the event tells them apart.
            const reset = window.event?.type === "dblclick" && l.assistant > 0
            // The library's own clamps must not overwrite what the user chose.
            if (meta.isUserInteraction !== false || reset) saveSplit(l)
          }}
        >
          {assistant && (
            <Activity key="assistant" mode={chatMounted ? "visible" : "hidden"}>
              {/* The column brings its own scroller, so the panel's wrapper must not scroll.
                The `!` beats the library's inline `overflow: auto` on that wrapper.
                At 0px the clip has no margin, or the card's edge would still show. */}
              {/* A collapsed panel is only 0px wide, so `inert` takes it out of the tab order. */}
              <ResizablePanel
                id="assistant"
                panelRef={panelRef}
                inert={collapsed && !floats}
                collapsible={!chatOnly}
                collapsedSize={0}
                defaultSize={chatOnly ? "100%" : `${CHAT_DEFAULT}%`}
                minSize={chatOnly ? "0%" : `${SHELL.chatMin}px`}
                maxSize={chatOnly ? "100%" : `${SHELL.chatMax * 100}%`}
                className={paintsNothing || isMobile ? "overflow-hidden!" : "overflow-card!"}
              >
                <ShellCard
                  role="region"
                  aria-label="Chat"
                  surface={isMobile ? "ground" : floats ? "floating" : "card"}
                  className={cn(
                    "h-full min-h-0",
                    // Positioned against the wrapper, so the collapsed panel does not clip it.
                    floats && "absolute inset-y-0 left-0 z-overlay w-(--chat-float-width)",
                  )}
                >
                  <Suspense fallback={<Spinner />}>{assistant}</Suspense>
                </ShellCard>
              </ResizablePanel>
            </Activity>
          )}
          {assistant && !isMobile && !chatOnly && (
            <ResizableHandle
              key="handle"
              aria-label={chatHidden ? "Show chat" : "Resize chat"}
              // The button above stands in while the window closes the chat.
              disabled={closed}
              aria-hidden={closed || undefined}
              className={cn(
                "w-(--stage-gap) bg-transparent hover:bg-transparent hover:after:bg-primary after:w-0.5",
                // Disabled alone still matches :hover.
                closed && "pointer-events-none",
              )}
            >
              {chatHidden && (
                <Surface
                  variant="grip"
                  render={<span />}
                  data-testid="chat-grip"
                  className="pointer-events-none z-raised h-12 w-1.5 shrink-0"
                />
              )}
            </ResizableHandle>
          )}
          {!chatOnly && (
            <Activity key="editor" mode={editorVisible ? "visible" : "hidden"}>
              <ResizablePanel
                id="editor-area"
                minSize="30%"
                onResize={onStageResize}
                className="overflow-card!"
              >
                {children}
              </ResizablePanel>
            </Activity>
          )}
        </ResizablePanelGroup>
      </div>
    </>
  )
}
