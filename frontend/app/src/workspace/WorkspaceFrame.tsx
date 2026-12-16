/**
 * The workspace frame, one of three layouts depending on whether the stage has
 * anything open and whether the chat is showing, all rendered from one stable
 * tree so switching layouts never remounts the chat. An empty editor in an untouched
 * project hands the whole frame to the chat, full width - there is nothing else
 * to look at yet. Once a tab is open, or the project has any content, the frame
 * splits the editor and the chat side by side (draggable, remembered per
 * session), or shows the editor alone when the chat is closed. On mobile there
 * is never a split. The chat toggle swaps the whole frame between the editor
 * and the full-frame chat, driven by the non-persisted mobile view rather than
 * the desktop preference, and opening a tab brings the editor forward. The
 * project tree lives in the app sidebar, not here.
 */
import { Activity, Suspense, useEffect, useState, type ReactNode } from "react"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
  type Layout,
} from "@/components/ui/resizable"
import { Spinner } from "@/components/ui/spinner"
import { useIsMobile } from "@/hooks/use-mobile"
import { isMac } from "@/lib/keys"
import { toggleChat } from "./actions"
import { isStageEmpty, useLayoutStore } from "./layout/store"
import { TabWatchers } from "./TabWatchers"
import { useDeclareEmptyContent } from "./use-chat-fill"
import { useChatShowing } from "./use-chat-showing"

/** The split's key in the frame's per-surface sizes. */
const SURFACE = "workspace-split"

export function WorkspaceFrame({
  chat,
  hasEmpty = false,
  children,
}: {
  /** Called with fill=true when the chat is the only column. */
  chat?: (opts: { fill: boolean }) => ReactNode
  /** The stage shows its own content while empty, so the chat does not fill the frame. */
  hasEmpty?: boolean
  children: ReactNode
}) {
  // Tells the header toggle, the frame reads the prop so the first paint is right.
  useDeclareEmptyContent(hasEmpty)
  const stageEmpty = useLayoutStore(isStageEmpty)
  const chatFill = stageEmpty && !hasEmpty
  const chatShowing = useChatShowing()
  const isMobile = useIsMobile()
  // Read once at mount, the group keeps its own layout afterwards.
  const [layout] = useState(
    () => useLayoutStore.getState().frame.sizes[SURFACE] as Layout | undefined,
  )

  // mod+alt+B toggles the chat, a no-op while the chat fills the frame.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.shiftKey || !e.altKey) return
      if (e.key.toLowerCase() !== "b") return
      e.preventDefault()
      if (chatFill) return
      toggleChat()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [chatFill])

  // One tree for every layout so a layout change never remounts the chat or editor.
  // A hidden pane is an Activity, which closes its effects (the live stream) but keeps state and DOM.
  const split = !!chat && !chatFill && chatShowing && !isMobile
  const chatVisible = chatFill || chatShowing
  const editorVisible = !chat || (!chatFill && !(isMobile && chatShowing))

  return (
    <>
      <TabWatchers />
      <ResizablePanelGroup
        orientation="horizontal"
        className="min-h-0 flex-1 bg-ground p-(--stage-gap)"
        defaultLayout={layout}
        onLayoutChanged={(l) => {
          // A lone panel's 100% layout must not overwrite the saved split.
          if ("editor-area" in l && "chat" in l) useLayoutStore.getState().setSizes(SURFACE, l)
        }}
      >
        <Activity key="editor" mode={editorVisible ? "visible" : "hidden"}>
          <ResizablePanel id="editor-area" minSize="30%">
            {children}
          </ResizablePanel>
        </Activity>
        {split && (
          <ResizableHandle
            key="handle"
            className="w-(--stage-gap) bg-transparent hover:bg-transparent hover:after:bg-primary after:w-0.5"
          />
        )}
        {chat && (
          <Activity key="chat" mode={chatVisible ? "visible" : "hidden"}>
            {/* The chat pane brings its own scroller, so the panel's wrapper must not scroll.
                The `!` beats the library's inline `overflow: auto` on that wrapper. */}
            <ResizablePanel
              id="chat"
              defaultSize="50%"
              minSize="220px"
              collapsible
              className="overflow-hidden! bg-ground"
            >
              <Suspense fallback={<Spinner />}>{chat({ fill: !split })}</Suspense>
            </ResizablePanel>
          </Activity>
        )}
      </ResizablePanelGroup>
    </>
  )
}
