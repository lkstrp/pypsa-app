/** Which assistant feedback drafts were sent, kept per user in this browser, and in memory in case storage is blocked. */
import { create } from "zustand"
import { readUserString, writeUserString } from "@/lib/user-storage"

const KEY = "pypsa-feedback-draft-sent:"

const useSentStore = create<{ sent: Record<string, true> }>(() => ({ sent: {} }))

export function markDraftSent(id: string): void {
  writeUserString(KEY + id, "1")
  useSentStore.setState((s) => ({ sent: { ...s.sent, [id]: true } }))
}

export function useDraftSent(id: string): boolean {
  const inMemory = useSentStore((s) => s.sent[id] === true)
  return inMemory || readUserString(KEY + id) === "1"
}

/** Drops the in-memory marks, as a page reload would; stored marks stay. */
export function resetSentDraftsForTests(): void {
  useSentStore.setState({ sent: {} })
}
