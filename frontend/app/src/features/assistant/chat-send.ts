import { useEffect, useState } from "react"
import { useSendAgentMessage, type OutgoingMessage } from "@/lib/api/queries"
import { viewContext, watchSession } from "@/workspace"
import { toAnswers, type AskContextValue, type Batch, type Picks } from "./ask"
import {
  clearChatDraft,
  peekChatDraft,
  restoreChatDraft,
  sessionDraftKey,
  stashChatDraft,
  subscribeChatDraft,
} from "./drafts"
import { useRequestedMessage } from "./sessions"

/** Owns a session's composer input and every send into it. `blocked` is the caller's own reason not to send. */
export function useChatSend({
  sessionId,
  projectId,
  batch,
  picks,
  blocked,
}: {
  sessionId: string
  projectId: string
  batch: Batch | undefined
  picks: Picks
  blocked: boolean
}) {
  const send = useSendAgentMessage(sessionId)
  const draftKey = sessionDraftKey(sessionId)
  const [input, setInput] = useState(() => peekChatDraft(draftKey) ?? "")
  const changeInput = (text: string) => {
    setInput(text)
    stashChatDraft(draftKey, text)
  }
  // A send started by an earlier instance of this pane restores here when rejected.
  useEffect(() => subscribeChatDraft(draftKey, setInput), [draftKey])

  /** Sends one message; the stream announces the turn it starts. `useMutation`
   * hands back a fresh result object every render, so wrapping this in
   * `useCallback` would buy no stable identity anyway. */
  const startTurn = (message: OutgoingMessage, onSent?: () => void, onFailed?: () => void) => {
    watchSession(sessionId)
    // mutateAsync, not mutate: per-call callbacks are dropped once the pane unmounts.
    send.mutateAsync(message).then(
      () => onSent?.(),
      () => onFailed?.(),
    )
  }

  // One rule for every rejected send: its text goes back in front of the stash,
  // into whichever composer for this session is mounted. The stash is cleared at
  // send start so a pane that unmounts mid-flight leaves none behind, and the
  // input is cleared only when a send lands.
  const submit = (message: Omit<OutgoingMessage, "context">, onRejected?: () => void) => {
    const sent = input
    clearChatDraft(draftKey)
    startTurn(
      { ...message, context: viewContext(projectId) },
      () => {
        setInput("")
      },
      () => {
        restoreChatDraft(draftKey, sent)
        onRejected?.()
      },
    )
  }

  // A lone card send leaves the composer draft alone.
  const submitLone = (message: Omit<OutgoingMessage, "context">, onRejected: () => void) =>
    startTurn({ ...message, context: viewContext(projectId) }, undefined, onRejected)

  // A requested message (`requestChatMessage`) leaves the draft alone until it is
  // rejected, then follows the same restore rule as a typed send.
  const submitRequested = (text: string) =>
    startTurn({ content: text, context: viewContext(projectId) }, undefined, () =>
      restoreChatDraft(draftKey, text),
    )
  useRequestedMessage(projectId, !send.isPending && !blocked, submitRequested)

  // Card sends hold the cards off until the stream echoes the answer row.
  const [sentBatch, setSentBatch] = useState<string>()
  const cardsBusy = send.isPending || (batch !== undefined && sentBatch === batch.id)
  const sendCards: AskContextValue["send"] = (picked, { withText = false } = {}) => {
    if (cardsBusy) return
    setSentBatch(batch?.id)
    const reset = () => setSentBatch(undefined)
    if (withText) submit({ content: input.trim(), answers: picked }, reset)
    else submitLone({ content: "", answers: picked }, reset)
  }

  // Typing over an open batch sends the touched picks.
  const submitTyped = (message: Omit<OutgoingMessage, "context">) => {
    const own = batch ? toAnswers(batch.questions, picks, { ownOnly: true }) : []
    submit(own.length > 0 ? { ...message, answers: own } : message)
  }

  return {
    input,
    changeInput,
    submitTyped,
    sendCards,
    cardsBusy,
    sendPending: send.isPending,
    hasText: input.trim() !== "",
  }
}
