/**
 * Whether the chat fills the whole frame and cannot be hidden: the editor has
 * no open tabs and the URL is not an unresolvable project path, which the
 * editor area has to show as not found. Shared by WorkspaceFrame and
 * ChatToggle so they never disagree. Split from WorkspaceFrame.tsx so the hook
 * can be imported on its own without pulling in JSX, which would trip the
 * fast-refresh only-export-components lint rule.
 */
import { useLocation, useParams } from "react-router"
import { resolveLocation } from "./codec"
import { isEditorEmpty, useTabStore } from "./store"

/**
 * Whether the URL is a project path the store can't resolve. The editor's
 * not-found state and the chat fill both read this, so they always agree. The
 * project root resolves as the empty workspace, not as unknown.
 */
export function useUnknownLocation(): boolean {
  const { pathname, search } = useLocation()
  const { projectId } = useParams()
  return !!projectId && resolveLocation(pathname, search, projectId).status === "unknown"
}

export function useChatFill(): boolean {
  const isEmpty = useTabStore(isEditorEmpty)
  const unknown = useUnknownLocation()
  return isEmpty && !unknown
}
