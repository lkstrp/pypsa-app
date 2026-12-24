import { useCallback, useMemo, useRef, useState } from "react"
import type { StickToBottomContext } from "use-stick-to-bottom"
import { Conversation, ConversationContent, ConversationFocus } from "./Conversation"
import { PromptInput } from "./PromptInput"
import { ChatMessage } from "./ChatMessage"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { RunningLine } from "./RunningLine"
import { liveItems, watchOwners } from "./live-work"
import type { Reveal } from "./WorkTimeline"
import { coveredChips, liveReply, messageActions, repeatsStepDot, turnViewOf } from "./turn"
import type { AgentSessionView, MonitorResponse } from "@/lib/api/types"
import { useCancelAgentSession, useRegenerateMessage, useSetActiveVersion } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useAuth } from "@/lib/stores/auth"
import { useChatOnly, watchSession } from "@/workspace"
import { ChatProjectContext, ChatSessionContext } from "./chat-project"
import {
  AskContext,
  answeredValues,
  batchStates,
  openBatch,
  questionIndex,
  seedPicks,
  type AskContextValue,
  type Picks,
} from "./ask"
import { useChatSend } from "./chat-send"

/**
 * One conversation over the caller's `useSessionView` data, plus the composer.
 */
export function ChatPane({
  sessionId,
  projectId,
  view,
  monitors,
}: {
  sessionId: string
  projectId: string
  view: AgentSessionView | undefined
  /** The view's monitors, from `useResolvedMonitors`. */
  monitors: MonitorResponse[]
}) {
  const chatOnly = useChatOnly()
  const regenerate = useRegenerateMessage(sessionId)
  const setVersion = useSetActiveVersion(sessionId)
  const cancel = useCancelAgentSession(sessionId)
  const { agent, mode } = useAuth()
  // Until the version loads, `agent` is only a default, so the composer stays usable.
  const noWorkingModel = mode !== "loading" && agent === "unconfigured"
  const messages = useMemo(() => view?.messages ?? [], [view?.messages])
  const last = messages.length - 1
  const states = useMemo(() => batchStates(messages), [messages])
  const answers = useMemo(() => answeredValues(messages), [messages])
  const questions = useMemo(() => questionIndex(messages), [messages])
  const batch = useMemo(() => openBatch(messages, states), [messages, states])
  const live = liveReply(messages)
  const ownersRef = useRef<ReturnType<typeof watchOwners>>(undefined)
  const watches = useMemo(
    () => (ownersRef.current = watchOwners(messages, monitors, ownersRef.current)),
    [messages, monitors],
  )
  const running = useMemo(() => liveItems(messages, monitors), [messages, monitors])
  const covered = useMemo(() => coveredChips(messages), [messages])
  const lastReplyId = messages.findLast((m) => m.role === "assistant")?.id
  const conversation = useRef<StickToBottomContext>(null)
  const [reveal, setReveal] = useState<Reveal & { messageId: string }>()
  const revealRow = (messageId: string, rowId: string) => {
    // Still following the bottom, the unfold would snap the thread back down.
    conversation.current?.stopScroll()
    setReveal((prev) => ({ messageId, rowId, n: (prev?.n ?? 0) + 1 }))
  }
  // Touched picks sit on the seeded defaults, per live batch.
  const [touchedPicks, setTouchedPicks] = useState<{
    id?: string
    picks: Picks
  }>({ picks: {} })
  const picks = useMemo<Picks>(() => {
    const seeded = batch ? seedPicks(batch.questions) : {}
    return touchedPicks.id === batch?.id ? { ...seeded, ...touchedPicks.picks } : seeded
  }, [batch, touchedPicks])

  const blocked = regenerate.isPending || noWorkingModel
  const { input, changeInput, submitTyped, sendCards, cardsBusy, sendPending, hasText } =
    useChatSend({ sessionId, projectId, batch, picks, blocked })

  // The memoized ChatMessage needs callbacks that keep their identity, so they are
  // built once and read the latest mutation through a ref, which also lets the
  // regenerate click check the in-flight state at click time.
  const busy = sendPending || regenerate.isPending || setVersion.isPending
  const regenerateRef = useRef(regenerate)
  regenerateRef.current = regenerate
  const setVersionRef = useRef(setVersion)
  setVersionRef.current = setVersion
  const onRegenerate = useCallback(
    (id: string) => {
      const { isPending, mutate } = regenerateRef.current
      if (isPending) return
      watchSession(sessionId)
      mutate(id)
    },
    [sessionId],
  )
  // `index` is the 1-based target version.
  const onSetVersion = useCallback(
    (id: string, index: number) => setVersionRef.current.mutate({ messageId: id, index }),
    [],
  )

  const ask: AskContextValue = {
    states,
    picks,
    answers,
    questions,
    hasText,
    setPick: (questionId, values) =>
      setTouchedPicks((prev) => ({
        id: batch?.id,
        picks: {
          ...(prev.id === batch?.id ? prev.picks : {}),
          [questionId]: { values, touched: true },
        },
      })),
    busy: cardsBusy,
    send: sendCards,
  }
  const answerPlaceholder = batch && "Or reply in your own words…"

  const composer = (
    <PromptInput
      className="w-full"
      value={input}
      onChange={changeInput}
      onSubmit={submitTyped}
      status={live ? "streaming" : "ready"}
      onStop={() => cancel.mutate()}
      disabled={sendPending || blocked}
      placeholder={
        noWorkingModel ? "No working model yet" : (answerPlaceholder ?? "Ask about your networks…")
      }
      hint={
        noWorkingModel ? (
          <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
        ) : undefined
      }
    />
  )

  // Memoized so the last row's props hold between stream writes.
  const totalTokens = view?.total_tokens ?? null
  const totalCost = view?.cost
  const sessionTotals = useMemo(
    () => (totalCost ? { tokens: totalTokens, cost: totalCost } : undefined),
    [totalTokens, totalCost],
  )

  return (
    <ChatProjectContext.Provider value={projectId}>
      <ChatSessionContext.Provider value={sessionId}>
        <AskContext.Provider value={ask}>
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            <Conversation contextRef={conversation}>
              <ConversationFocus projectId={projectId} sessionId={sessionId} ready={view} />
              <ConversationContent narrow={chatOnly}>
                {messages.map((m, i) => {
                  const coveredRuns = covered.get(m.id)
                  if (coveredRuns === null || repeatsStepDot(m, messages[i - 1])) return null
                  const actions = messageActions(m, i, last, {
                    busy,
                    live: live != null,
                  })
                  return (
                    <ChatMessage
                      key={m.id}
                      view={turnViewOf(m, sessionId)}
                      coveredRuns={coveredRuns}
                      canRegenerate={actions.regenerate}
                      onRegenerate={onRegenerate}
                      canSetVersion={actions.setVersion}
                      onSetVersion={onSetVersion}
                      versionPending={i === last && busy}
                      isLast={i === last}
                      sessionTotals={i === last ? sessionTotals : undefined}
                      watches={watches.get(m.id)}
                      lastReply={watches.has(m.id) && m.id === lastReplyId}
                      reveal={reveal?.messageId === m.id ? reveal : undefined}
                    />
                  )
                })}
              </ConversationContent>
            </Conversation>
            <div
              className={cn(
                "shrink-0 px-2 pt-1.5 pb-2 md:px-3.5",
                chatOnly && "mx-auto w-full max-w-160",
              )}
            >
              <RunningLine items={running} onReveal={revealRow} />
              {composer}
            </div>
          </div>
        </AskContext.Provider>
      </ChatSessionContext.Provider>
    </ChatProjectContext.Provider>
  )
}
