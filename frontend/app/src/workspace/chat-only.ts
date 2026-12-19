/** The workspace's chat-only mode: the assistant alone on the ground while a project is fresh. */
import { useState } from "react"
import { useProjectContents, useProjectNetworks } from "@/lib/api/queries"
import { isStageEmpty, useLayoutStore } from "./layout/store"

export type ChatOnlyState = "chat-only" | "split" | "pending"

/** Whether the workspace is in chat-only mode. */
export const useChatOnly = () => useLayoutStore((s) => s.chatOnly)

/** Chat-only without a project or while a fresh project is empty with no tab open, and "split" once a tab has opened for that id. */
export function useChatOnlyState(projectId: string | undefined): ChatOnlyState {
  const hasTab = useLayoutStore(
    (s) => !!projectId && s.activeProjectId === projectId && !isStageEmpty(s),
  )
  const [opened, setOpened] = useState({ id: projectId, tab: false })
  // A failed read falls back to split rather than taking the workspace down.
  const contents = useProjectContents(projectId, { throwOnError: false })
  const networks = useProjectNetworks(projectId, { throwOnError: false })

  if (opened.id !== projectId) setOpened({ id: projectId, tab: hasTab })
  else if (hasTab && !opened.tab) setOpened({ id: projectId, tab: true })

  if (!projectId) return "chat-only"
  if (hasTab || (opened.id === projectId && opened.tab)) return "split"
  if (contents.isError || networks.isError) return "split"
  if (contents.isPending || networks.isPending) return "pending"
  const empty =
    !networks.data?.data.length && !contents.data?.runs.length && !contents.data?.reports.length
  return empty ? "chat-only" : "split"
}
