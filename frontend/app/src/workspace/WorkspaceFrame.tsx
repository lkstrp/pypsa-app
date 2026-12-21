/** The assistant column and the stage in one resizable group, swapping one at a time below md. */
import { Activity, Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { useGroupRef, usePanelRef } from "react-resizable-panels"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
  type Layout,
} from "@/components/ui/resizable"
import { Spinner } from "@/components/ui/spinner"
import { Surface } from "@/components/ui/surface"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useShortcut } from "@/lib/shortcuts/dispatch"
import { useLayoutStore } from "./layout/store"
import { TabWatchers } from "./TabWatchers"
import { useGroupCap } from "./use-group-cap"
import { closeFocusedTab, newGroupFromFocused, switchTab } from "./actions"

/** The split's key in the frame's per-surface sizes. */
const SURFACE = "workspace-split"
const DEFAULT_SPLIT: Layout = { assistant: 28, "editor-area": 72 }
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
  const isMobile = useIsMobile()
  useShortcut("group.new", newGroupFromFocused, !isMobile)
  useShortcut("tab.close", closeFocusedTab)
  useShortcut("tab.prev", () => switchTab(-1))
  useShortcut("tab.next", () => switchTab(1))
  const mobileChat = useLayoutStore((s) => s.frame.mobileView === "chat")
  const chatHidden = useLayoutStore((s) => s.frame.chatHidden)
  // Not useChatShowing: a desktop column collapsed by chatHidden keeps its live stream running.
  const chatMounted = !isMobile || mobileChat || chatOnly
  // Chat-only and anything below md ignore the preference.
  const collapsed = chatHidden && !chatOnly && !isMobile
  // Read once at mount, the group keeps its own layout afterwards.
  const [layout] = useState(() => {
    const { frame } = useLayoutStore.getState()
    if (frame.chatHidden && !chatOnly && !isMobile) return HIDDEN_SPLIT
    return frame.sizes[SURFACE] as Layout | undefined
  })

  // One tree for every layout so a layout change never remounts the column or the stage.
  // A hidden pane is an Activity, which closes its effects (the live stream) but keeps state and DOM.
  const groupRef = useGroupRef()
  const panelRef = usePanelRef()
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
      const saved = useLayoutStore.getState().frame.sizes[SURFACE] as Layout | undefined
      group.setLayout(saved ?? DEFAULT_SPLIT)
    }
  }
  useEffect(() => syncCollapse.current(), [collapsed, chatOnly])

  const editorVisible = !assistant || !(isMobile && chatMounted)

  return (
    <>
      <TabWatchers />
      <ResizablePanelGroup
        groupRef={groupRef}
        orientation="horizontal"
        className="min-h-0 flex-1 px-(--stage-gap) pb-(--stage-gap)"
        defaultLayout={layout}
        onLayoutChange={(l) => {
          if (syncPending.current && "assistant" in l) syncCollapse.current()
          if (applySplit.current && "editor-area" in l && "assistant" in l) {
            applySplit.current = false
            // Chat-only cannot show or clear chatHidden, so leaving it always shows the column.
            const store = useLayoutStore.getState()
            if (syncStore.current) store.setChatHidden(false)
            groupRef.current?.setLayout(
              (store.frame.sizes[SURFACE] as Layout | undefined) ?? DEFAULT_SPLIT,
            )
          }
        }}
        onLayoutChanged={(l) => {
          // A lone panel's 100% layout must not overwrite the saved split.
          if (!("editor-area" in l && "assistant" in l)) return
          const store = useLayoutStore.getState()
          // Below md the column is never a collapsed panel, so the preference stays as it is.
          if (l.assistant === 0) {
            if (syncStore.current) store.setChatHidden(true)
            return
          }
          store.setSizes(SURFACE, l)
          if (syncStore.current) store.setChatHidden(false)
        }}
      >
        {assistant && (
          <Activity key="assistant" mode={chatMounted ? "visible" : "hidden"}>
            {/* The column brings its own scroller, so the panel's wrapper must not scroll.
                The `!` beats the library's inline `overflow: auto` on that wrapper. */}
            {/* A collapsed panel is only 0px wide, so `inert` takes it out of the tab order. */}
            <ResizablePanel
              id="assistant"
              panelRef={panelRef}
              inert={collapsed}
              collapsible={!chatOnly}
              collapsedSize={0}
              defaultSize={chatOnly ? "100%" : "28%"}
              minSize={chatOnly ? "0%" : "300px"}
              maxSize={chatOnly ? "100%" : "45%"}
              className="overflow-hidden!"
            >
              <Suspense fallback={<Spinner />}>{assistant}</Suspense>
            </ResizablePanel>
          </Activity>
        )}
        {assistant && !isMobile && !chatOnly && (
          <ResizableHandle
            key="handle"
            aria-label={chatHidden ? "Show chat" : "Resize chat"}
            className="w-(--stage-gap) bg-transparent hover:bg-transparent hover:after:bg-primary after:w-0.5"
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
            <ResizablePanel id="editor-area" minSize="30%">
              {children}
            </ResizablePanel>
          </Activity>
        )}
      </ResizablePanelGroup>
    </>
  )
}
