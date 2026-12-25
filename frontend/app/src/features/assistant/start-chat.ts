import { useState } from "react"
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
import { isNotFound } from "@/lib/api/errors"
import { showChat, viewContext, watchSession } from "@/workspace"
import { peekStartProject, sessionDraftKey, setStartProject, stashChatDraft } from "./drafts"
import { useActiveSessions } from "./sessions"

/** Starts a chat, creating the project first when there is no `projectId`, and resolves to the project id or undefined on a failed create. */
export function useStartChat(projectId?: string) {
  const [sending, setSending] = useState(false)
  const createProject = useCreateProject()
  const qc = useQueryClient()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)

  const start = async (message: Omit<OutgoingMessage, "context">): Promise<string | undefined> => {
    setSending(true)
    // A retry after a failed session create must not make a second project.
    let resolvedProjectId = projectId ?? peekStartProject()
    try {
      if (!resolvedProjectId) {
        resolvedProjectId = (await createProject.mutateAsync({})).id
        setStartProject(resolvedProjectId)
        seedEmptyProject(qc, resolvedProjectId)
      }
      const session = await createAgentSession(qc, resolvedProjectId)
      // Once the project holds a chat, from Start or from its own page, Start must not reuse it.
      if (resolvedProjectId === peekStartProject()) setStartProject(undefined)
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
      // The project may have been deleted since, so the next retry makes a new one.
      if (!projectId && isNotFound(error)) setStartProject(undefined)
      return undefined
    } finally {
      // The composer stays mounted after a failed create and must take a retry.
      setSending(false)
    }
  }

  return { start, sending }
}

export type StartChat = ReturnType<typeof useStartChat>
