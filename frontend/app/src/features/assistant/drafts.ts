import { create } from "zustand"
import type { Picks } from "./ask"

/**
 * Unsent composer text, kept in memory so switching session or project and back
 * restores it. Composers write on every change, not at unmount.
 */
const stash = new Map<string, string>()

export const sessionDraftKey = (sessionId: string) => `session:${sessionId}`
/** Without a project, the Start composer's key. */
export const newChatDraftKey = (projectId?: string) => `new:${projectId ?? ""}`

export const peekChatDraft = (key: string): string | undefined => stash.get(key)

/** An empty text deletes the entry. */
export const stashChatDraft = (key: string, text: string) => {
  if (text) stash.set(key, text)
  else clearChatDraft(key)
}

export const clearChatDraft = (key: string) => {
  stash.delete(key)
  if (key === newChatDraftKey()) setStartProject(undefined)
}

/**
 * The project a failed first send from Start already made, for the retry to reuse.
 * It lives as long as the Start draft, or until the project holds a chat.
 */
let startProject: string | undefined

export const peekStartProject = () => startProject

export const setStartProject = (projectId: string | undefined) => {
  startProject = projectId
}

type DraftListener = (text: string) => void
const listeners = new Map<string, Set<DraftListener>>()

/** Follows restores written to `key`; keystroke writes do not notify. */
export const subscribeChatDraft = (key: string, listener: DraftListener): (() => void) => {
  const set = listeners.get(key) ?? new Set<DraftListener>()
  set.add(listener)
  listeners.set(key, set)
  return () => {
    set.delete(listener)
    if (set.size === 0 && listeners.get(key) === set) listeners.delete(key)
  }
}

/**
 * Puts a rejected message's text back: alone when the stash is blank, else in
 * front of it after a blank line. Mounted composers on `key` follow the result.
 */
export const restoreChatDraft = (key: string, rejected: string): string => {
  const base = peekChatDraft(key) ?? ""
  const restored = base.trim() ? `${rejected}\n\n${base}` : rejected
  stashChatDraft(key, restored)
  for (const listener of [...(listeners.get(key) ?? [])]) listener(restored)
  return restored
}

/** Per session, the touched picks of its open question batch, kept in memory like the text above. */
export const useTouchedPicks = create<Record<string, { batchId: string; picks: Picks }>>()(
  () => ({}),
)

export const touchPick = (
  sessionId: string,
  batchId: string,
  questionId: string,
  values: string[],
) =>
  useTouchedPicks.setState((all) => {
    const prev = all[sessionId]
    return {
      [sessionId]: {
        batchId,
        picks: {
          ...(prev?.batchId === batchId ? prev.picks : {}),
          [questionId]: { values, touched: true },
        },
      },
    }
  })
