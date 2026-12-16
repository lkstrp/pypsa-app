/**
 * Unsent composer text, kept in memory so switching session or project and back
 * restores it. Composers write on every change, not at unmount.
 */
const stash = new Map<string, string>()

export const sessionDraftKey = (sessionId: string) => `session:${sessionId}`
export const newChatDraftKey = (projectId: string) => `new:${projectId}`

export const peekChatDraft = (key: string): string | undefined => stash.get(key)

/** An empty text deletes the entry. */
export const stashChatDraft = (key: string, text: string) => {
  if (text) stash.set(key, text)
  else stash.delete(key)
}

export const clearChatDraft = (key: string) => {
  stash.delete(key)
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
