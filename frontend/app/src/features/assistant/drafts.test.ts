import { describe, expect, it, vi } from "vitest"
import { peekChatDraft, restoreChatDraft, stashChatDraft, subscribeChatDraft } from "./drafts"

describe("restoreChatDraft", () => {
  it.each([
    ["no stash", "restore-none", undefined, "Hello"],
    ["a whitespace stash", "restore-blank", "   ", "Hello"],
    ["a typed stash", "restore-typed", "x", "Hello\n\nx"],
  ])("puts the rejected text back over %s", (_, key, stash, expected) => {
    if (stash !== undefined) stashChatDraft(key, stash)
    const listener = vi.fn()
    const unsubscribe = subscribeChatDraft(key, listener)

    expect(restoreChatDraft(key, "Hello")).toBe(expected)
    expect(peekChatDraft(key)).toBe(expected)
    expect(listener).toHaveBeenCalledExactlyOnceWith(expected)
    unsubscribe()
  })

  it("does not call a listener after it unsubscribed", () => {
    const listener = vi.fn()
    subscribeChatDraft("restore-unsubscribed", listener)()

    restoreChatDraft("restore-unsubscribed", "Hello")
    expect(listener).not.toHaveBeenCalled()
  })
})
