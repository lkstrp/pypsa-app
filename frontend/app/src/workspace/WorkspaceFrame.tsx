/** The stage and the assistant column in one resizable group, swapping one at a time below md. */
import { Activity, Suspense, useState, type ReactNode } from "react"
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

export function WorkspaceFrame({
  assistant,
  children,
}: {
  assistant?: ReactNode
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
  const editorVisible = !assistant || !(isMobile && chatShowing)

  return (
    <>
      <TabWatchers />
      <ResizablePanelGroup
        orientation="horizontal"
        className="min-h-0 flex-1 bg-ground p-(--stage-gap)"
        defaultLayout={layout}
        onLayoutChanged={(l) => {
          // A lone panel's 100% layout must not overwrite the saved split.
          if ("editor-area" in l && "assistant" in l) useLayoutStore.getState().setSizes(SURFACE, l)
        }}
      >
        <Activity key="editor" mode={editorVisible ? "visible" : "hidden"}>
          <ResizablePanel id="editor-area" minSize="30%">
            {children}
          </ResizablePanel>
        </Activity>
        {assistant && !isMobile && (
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
              defaultSize="28%"
              minSize="300px"
              maxSize="45%"
              className="overflow-hidden! bg-ground"
            >
              <Suspense fallback={<Spinner />}>{assistant}</Suspense>
            </ResizablePanel>
          </Activity>
        )}
      </ResizablePanelGroup>
    </>
  )
}
