/** Which chat session each project shows: an id, null for the new-chat composer, absent for the latest. */
import { useEffect, useRef } from "react"
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { projectFilterQ, sessionShowsMessage, toast, useAgentSessions } from "@/lib/api/queries"
import type { AgentSessionSummary } from "@/lib/api/types"
import { isRecord } from "@/lib/persisted"
import { useAuth } from "@/lib/stores/auth"
import { persistedPerUser, rehydrateOnBind } from "@/lib/user-storage"
import { showChat } from "@/workspace/actions"

export interface ActiveSessionsState {
  /** Per project id, the chosen session; null is the new-chat composer, absent the latest session. */
  activeSessions: Record<string, string | null>
  /** Per project id, a message waiting for the mounted chat surface to send it; never persisted. */
  pendingMessage: Record<string, string>
  /** Per project id, a message the mounted chat should scroll to; never persisted. */
  focusMessage: Record<string, { sessionId: string; messageId: string }>
  setActiveSession: (projectId: string, sessionId: string) => void
  setFocusMessage: (
    projectId: string,
    target: { sessionId: string; messageId: string } | null,
  ) => void
  startNewChat: (projectId: string) => void
  setPendingMessage: (projectId: string, text: string | null) => void
}

type SessionsData = Pick<ActiveSessionsState, "activeSessions">

/** Keep non-empty string ids and null, everything else falls back to the default. */
export function parseSessions(raw: unknown): SessionsData {
  const p = isRecord(raw) ? raw : {}
  const activeSessions: Record<string, string | null> = {}
  if (isRecord(p.activeSessions)) {
    for (const [projectId, sessionId] of Object.entries(p.activeSessions)) {
      if (sessionId === null || (typeof sessionId === "string" && sessionId))
        activeSessions[projectId] = sessionId
    }
  }
  return { activeSessions }
}

export const useActiveSessions = create<ActiveSessionsState>()(
  persist(
    (set) => ({
      activeSessions: {},
      pendingMessage: {},
      focusMessage: {},

      setFocusMessage: (projectId, target) =>
        set((s) => {
          const { [projectId]: _drop, ...rest } = s.focusMessage
          return { focusMessage: target === null ? rest : { ...rest, [projectId]: target } }
        }),

      setPendingMessage: (projectId, text) =>
        set((s) => {
          const { [projectId]: _drop, ...rest } = s.pendingMessage
          return { pendingMessage: text === null ? rest : { ...rest, [projectId]: text } }
        }),

      setActiveSession: (projectId, sessionId) =>
        set((s) => ({ activeSessions: { ...s.activeSessions, [projectId]: sessionId } })),

      startNewChat: (projectId) =>
        set((s) => ({ activeSessions: { ...s.activeSessions, [projectId]: null } })),
    }),
    persistedPerUser<ActiveSessionsState, SessionsData>(
      "pypsa-assistant-sessions",
      parseSessions,
      (s) => ({
        activeSessions: s.activeSessions,
      }),
    ),
  ),
)

rehydrateOnBind(useActiveSessions)

/** Ask the project's chat to show its empty composer, and show the chat. */
export function requestNewChat(projectId: string): void {
  useActiveSessions.getState().startNewChat(projectId)
  showChat()
}

/** Ask the project's chat to send `text` as a user turn, and show the chat. */
export function requestChatMessage(projectId: string, text: string): void {
  useActiveSessions.getState().setPendingMessage(projectId, text)
  showChat()
}

/** Show a project's chat on `sessionId`. */
export function requestSession(projectId: string, sessionId: string): void {
  useActiveSessions.getState().setActiveSession(projectId, sessionId)
  showChat()
}

/** Show a project's chat on `sessionId` and scroll to `messageId` once it is on screen. */
export function requestMessageFocus(projectId: string, sessionId: string, messageId: string): void {
  const { setActiveSession, setFocusMessage } = useActiveSessions.getState()
  setActiveSession(projectId, sessionId)
  setFocusMessage(projectId, { sessionId, messageId })
  showChat()
}

/**
 * Scrolls to the message an origin link asked for once `ready`, then clears the request. `release`
 * runs first. A message the thread no longer shows, as after a regenerate, clears it with a notice.
 */
export function useFocusedMessage(
  projectId: string,
  sessionId: string,
  ready: unknown,
  release?: () => void,
): void {
  const target = useActiveSessions((s) => s.focusMessage[projectId])
  const checked = useRef<typeof target>(undefined)
  useEffect(() => {
    if (!target || target.sessionId !== sessionId || !ready) return
    const el = document.querySelector(`[data-message-id="${CSS.escape(target.messageId)}"]`)
    if (!el) {
      if (checked.current === target) return
      checked.current = target
      sessionShowsMessage(sessionId, target.messageId).then(
        (shown) => {
          const { focusMessage, setFocusMessage } = useActiveSessions.getState()
          if (shown || focusMessage[projectId] !== target) return
          setFocusMessage(projectId, null)
          toast.info("The chat no longer shows this message.")
        },
        // The session's own read reports a failing server.
        () => {},
      )
      return
    }
    release?.()
    el.scrollIntoView({ block: "center" })
    useActiveSessions.getState().setFocusMessage(projectId, null)
  }, [projectId, sessionId, target, ready, release])
}

/**
 * Hands a project's requested message (`requestChatMessage`) to `take` once `ready`,
 * clearing it first. The only reader of `pendingMessage`. The entry is read when
 * the effect runs, not at render, so a re-run never takes the same message twice.
 */
export function useRequestedMessage(
  projectId: string,
  ready: boolean,
  take: (text: string) => void,
): void {
  const takeRef = useRef(take)
  takeRef.current = take
  const pending = useActiveSessions((s) => s.pendingMessage[projectId])
  useEffect(() => {
    if (!ready || pending === undefined) return
    const { pendingMessage, setPendingMessage } = useActiveSessions.getState()
    const text = pendingMessage[projectId]
    if (text === undefined) return
    setPendingMessage(projectId, null)
    takeRef.current(text)
  }, [projectId, ready, pending])
}

/**
 * The session id to show: null is the composer; undefined is pending, a remembered or absent choice
 * waiting on the list; a gone choice falls back to the latest.
 * A remembered id is only honoured once the list carries it, so its view is never read for a session that may be gone.
 */
export function resolveActiveSession(
  choice: string | null | undefined,
  sessions: AgentSessionSummary[] | undefined,
): string | null | undefined {
  if (choice === null) return null
  if (choice !== undefined && sessions?.some((s) => s.id === choice)) return choice
  if (!sessions) return undefined
  return sessions[0]?.id ?? null
}

/** A project's session list and the id its choice resolves to. */
export function useProjectSessions(
  projectId: string | undefined,
  opts?: { throwOnError?: boolean },
): {
  sessions: AgentSessionSummary[] | undefined
  activeId: string | null | undefined
} {
  const { mode } = useAuth()
  const choice = useActiveSessions((s) => (projectId ? s.activeSessions[projectId] : undefined))
  const { data: sessions } = useAgentSessions(projectId ? projectFilterQ(projectId) : undefined, {
    ...opts,
    enabled: !!projectId && mode !== "loading",
  })
  return { sessions, activeId: resolveActiveSession(choice, sessions) }
}
