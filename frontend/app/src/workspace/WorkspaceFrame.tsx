/** The stage and the assistant column in one resizable group, swapping one at a time below md. */
import { Activity, Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { useGroupRef } from "react-resizable-panels"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
  type Layout,
} from "@/components/ui/resizable"
import { Spinner } from "@/components/ui/spinner"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useLayoutStore } from "./layout/store"
import { TabWatchers } from "./TabWatchers"
import { useChatShowing } from "./use-chat-showing"

/** The split's key in the frame's per-surface sizes. */
const SURFACE = "workspace-split"
const DEFAULT_SPLIT: Layout = { "editor-area": 72, assistant: 28 }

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
  const chatShowing = useChatShowing()
  const isMobile = useIsMobile()
  // Read once at mount, the group keeps its own layout afterwards.
  const [layout] = useState(
    () => useLayoutStore.getState().frame.sizes[SURFACE] as Layout | undefined,
  )

  // One tree for every layout so a layout change never remounts the column or the stage.
  // A hidden pane is an Activity, which closes its effects (the live stream) but keeps state and DOM.
  const groupRef = useGroupRef()
  const wasChatOnly = useRef(chatOnly)
  // Leaving chat-only brings the stage back beside the column at the saved split. The group
  // still holds one panel when this renders, so the split waits for the editor panel to register.
  const applySplit = useRef(false)
  useEffect(() => {
    if (wasChatOnly.current && !chatOnly) applySplit.current = true
    wasChatOnly.current = chatOnly
  }, [chatOnly])

  const editorVisible = !assistant || !(isMobile && chatShowing)

  return (
    <>
      <TabWatchers />
      <ResizablePanelGroup
        groupRef={groupRef}
        orientation="horizontal"
        className="min-h-0 flex-1 px-(--stage-gap) pb-(--stage-gap)"
        defaultLayout={layout}
        onLayoutChange={(l) => {
          if (applySplit.current && "editor-area" in l && "assistant" in l) {
            applySplit.current = false
            const saved = useLayoutStore.getState().frame.sizes[SURFACE] as Layout | undefined
            groupRef.current?.setLayout(saved ?? DEFAULT_SPLIT)
          }
        }}
        onLayoutChanged={(l) => {
          // A lone panel's 100% layout must not overwrite the saved split.
          if ("editor-area" in l && "assistant" in l) useLayoutStore.getState().setSizes(SURFACE, l)
        }}
      >
        {!chatOnly && (
          <Activity key="editor" mode={editorVisible ? "visible" : "hidden"}>
            <ResizablePanel id="editor-area" minSize="30%">
              {children}
            </ResizablePanel>
          </Activity>
        )}
        {assistant && !isMobile && !chatOnly && (
          <ResizableHandle
            key="handle"
            className="w-(--stage-gap) bg-transparent hover:bg-transparent hover:after:bg-primary after:w-0.5"
          />
        )}
        {assistant && (
          <Activity key="assistant" mode={chatShowing ? "visible" : "hidden"}>
            {/* The column brings its own scroller, so the panel's wrapper must not scroll.
                The `!` beats the library's inline `overflow: auto` on that wrapper. */}
            <ResizablePanel
              id="assistant"
              defaultSize={chatOnly ? "100%" : "28%"}
              minSize={chatOnly ? "0%" : "300px"}
              maxSize={chatOnly ? "100%" : "45%"}
              className="overflow-hidden!"
            >
              <Suspense fallback={<Spinner />}>{assistant}</Suspense>
            </ResizablePanel>
          </Activity>
        )}
      </ResizablePanelGroup>
    </>
  )
}
