import { render } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useStickToBottomContext } from "use-stick-to-bottom"
import { Conversation, ConversationContent, ConversationFocus } from "./Conversation"
import { requestMessageFocus, useActiveSessions } from "./sessions"

beforeEach(() => {
  useActiveSessions.setState({ activeSessions: {}, focusMessage: {} })
})

describe("ConversationFocus", () => {
  it("releases the stick-to-bottom lock before it scrolls to the message", () => {
    const lock: { escaped?: () => boolean } = {}
    const Probe = () => {
      const { state } = useStickToBottomContext()
      lock.escaped = () => state.escapedFromLock
      return null
    }
    const seen: boolean[] = []
    Element.prototype.scrollIntoView = vi.fn(() => {
      seen.push(lock.escaped!())
    })
    requestMessageFocus("p1", "s1", "m1")
    render(
      <Conversation>
        <Probe />
        <ConversationFocus projectId="p1" sessionId="s1" ready={{}} />
        <ConversationContent>
          <div data-message-id="m1" />
        </ConversationContent>
      </Conversation>,
    )
    expect(seen).toEqual([true])
  })
})
