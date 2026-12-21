import { useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import {
  createAgentSession,
  seedSessionView,
  sendAgentMessage,
  showApiError,
  seedEmptyProject,
  useCreateProject,
  type OutgoingMessage,
} from "@/lib/api/queries"
import { showChat, viewContext, watchSession } from "@/workspace"
import { sessionDraftKey, stashChatDraft } from "./drafts"
import { useActiveSessions } from "./sessions"

/** Starts a chat, creating the project first when there is no `projectId`, and resolves to the project id or undefined on a failed create. */
export function useStartChat(projectId?: string) {
  const [sending, setSending] = useState(false)
  const createProject = useCreateProject()
  // A retry after a failed session create must not make a second project.
  const createdProjectId = useRef<string | null>(null)
  const qc = useQueryClient()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)

  const start = async (
    message: Omit<OutgoingMessage, "context">,
    topic: string | null,
  ): Promise<string | undefined> => {
    setSending(true)
    let resolvedProjectId = projectId ?? createdProjectId.current ?? undefined
    try {
      if (!resolvedProjectId) {
        resolvedProjectId = (await createProject.mutateAsync({})).id
        createdProjectId.current = resolvedProjectId
        seedEmptyProject(qc, resolvedProjectId)
      }
      const session = await createAgentSession(qc, resolvedProjectId, topic)
      // A failed send, such as a 409, still leaves the session watched.
      watchSession(session.id)
      let sent: { messageId: string; content: string } | undefined
      try {
        const turn = await sendAgentMessage(session.id, {
          ...message,
          context: viewContext(resolvedProjectId),
        })
        sent = { messageId: turn.message_id, content: message.content }
      } catch (error) {
        showApiError(error)
        stashChatDraft(sessionDraftKey(session.id), message.content)
      }
      // Seeded before the switch, so the chat column's first render already holds the session.
      seedSessionView(qc, session, sent)
      setActiveSession(resolvedProjectId, session.id)
      showChat()
      return resolvedProjectId
    } catch (error) {
      // The project create reports its own failure, so a resolved project id means the session create failed.
      if (resolvedProjectId) showApiError(error)
      return undefined
    } finally {
      // Project Home stays mounted after a start, so its tiles must come back.
      setSending(false)
    }
  }

  return { start, sending }
}

export type StartChat = ReturnType<typeof useStartChat>
