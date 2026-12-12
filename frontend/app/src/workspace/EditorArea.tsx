import { useIsMobile } from "@/hooks/use-mobile"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { focusedGroupIdOf, groupsOf, useTabStore } from "./store"
import { ChatToggle } from "./ChatToggle"
import { EditorGroup, EmptyEditor } from "./EditorGroup"
import { useTabDropMonitor } from "./use-tab-drop"
import { useUnknownLocation } from "./use-chat-fill"

/**
 * The editor groups: one full-size, or two side by side. A location the store
 * doesn't speak for (an unresolvable URL) renders as "not found" in the focused
 * group, without touching the URL — a stale link should say so, not silently
 * land somewhere else.
 */
export function EditorArea() {
  useTabDropMonitor()
  const groups = useTabStore(groupsOf)
  const isMobile = useIsMobile()
  const focusedGroupId = useTabStore(focusedGroupIdOf)
  const notFound = useUnknownLocation()

  // No groups at all means no project is active yet, so the column has nothing
  // to lay out and says what it would hold instead. An empty editor on a
  // project route is only visible on an unresolvable URL, which shows not
  // found; otherwise the chat fills the frame there.
  // On desktop the rightmost strip is the header, so the chat toggle trails it.
  const toggle = isMobile ? undefined : <ChatToggle />
  if (groups.length === 0) return <EmptyEditor />
  if (groups.length === 1) {
    return <EditorGroup group={groups[0]} notFound={notFound} trailing={toggle} />
  }

  const [left, right] = groups
  return (
    // Keyed by the group ids: a fresh split starts at 50/50 rather than
    // inheriting the layout of a split that no longer exists.
    <ResizablePanelGroup key={`${left.id}+${right.id}`} orientation="horizontal" className="h-full">
      <ResizablePanel id={left.id} minSize="20%">
        <EditorGroup group={left} notFound={notFound && left.id === focusedGroupId} />
      </ResizablePanel>
      <ResizableHandle />
      <ResizablePanel id={right.id} minSize="20%">
        <EditorGroup
          group={right}
          notFound={notFound && right.id === focusedGroupId}
          trailing={toggle}
        />
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
