/** The workspace's chat-only mode, the assistant alone with no stage beside it. */
import { useState } from "react"
import { useProjectContents, useProjectNetworks } from "@/lib/api/queries"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { isStageEmpty, useLayoutStore } from "./layout/store"

export type ChatOnlyState = "chat-only" | "split" | "pending"

/** Whether the workspace is in chat-only mode. */
export const useChatOnly = () => useLayoutStore((s) => s.chatOnly)

/** The chat-only state, which below md never returns for a project once a tab has opened. */
export function useChatOnlyState(projectId: string | undefined): ChatOnlyState {
  const isMobile = useIsMobile()
  const isActive = useLayoutStore((s) => !!projectId && s.activeProjectId === projectId)
  const hasTab = useLayoutStore((s) => isActive && !isStageEmpty(s))
  const [opened, setOpened] = useState({ id: projectId, tab: false })
  // Only the mobile rule reads the project's contents.
  const readId = isMobile ? projectId : undefined
  // A failed read falls back to split rather than taking the workspace down.
  const contents = useProjectContents(readId, { throwOnError: false })
  const networks = useProjectNetworks(readId, { throwOnError: false })

  if (opened.id !== projectId) setOpened({ id: projectId, tab: hasTab })
  else if (hasTab && !opened.tab) setOpened({ id: projectId, tab: true })

  if (!projectId) return "chat-only"
  if (!isMobile) {
    // Pending until the store holds this project, as chat-only then split would show a hidden chat.
    if (!isActive) return "pending"
    return hasTab ? "split" : "chat-only"
  }
  if (hasTab || (opened.id === projectId && opened.tab)) return "split"
  if (contents.isError || networks.isError) return "split"
  if (contents.isPending || networks.isPending) return "pending"
  const empty =
    !networks.data?.data.length && !contents.data?.runs.length && !contents.data?.reports.length
  return empty ? "chat-only" : "split"
}
