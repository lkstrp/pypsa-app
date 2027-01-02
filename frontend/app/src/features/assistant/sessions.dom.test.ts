import { renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentSessionSummary } from "@/lib/api/types"
import { bindUser } from "@/lib/user-storage"
import { ME, stubFetch, toasts } from "@/test/query-harness"
import { assistantMessage, session } from "./chat-pane.test.fixtures"
import {
  parseSessions,
  requestMessageFocus,
  resolveActiveSession,
  useActiveSessions,
  useFocusedMessage,
} from "./sessions"

const summary = (id: string) => ({ id }) as AgentSessionSummary

const store = () => useActiveSessions.getState()

describe("active chat session per project", () => {
  beforeEach(() => {
    useActiveSessions.setState({ activeSessions: {} })
  })

  it("remembers one session per project", () => {
    store().setActiveSession("p1", "s1")
    store().setActiveSession("p2", "s2")
    store().setActiveSession("p1", "s9")
    expect(store().activeSessions).toEqual({ p1: "s9", p2: "s2" })
  })

  it("startNewChat writes null for the project, not a deletion", () => {
    store().setActiveSession("p1", "s1")
    store().setActiveSession("p2", "s2")
    store().startNewChat("p1")
    expect(store().activeSessions).toEqual({ p1: null, p2: "s2" })
    expect("p1" in store().activeSessions).toBe(true)
  })
})

describe("resolveActiveSession", () => {
  const list = [summary("a"), summary("b")]
  it.each([
    ["null shows the composer", null, list, null],
    ["null shows the composer on an empty list", null, [], null],
    ["a string waits for the list to load", "x", undefined, undefined],
    ["absent waits for the list to load", undefined, undefined, undefined],
    ["null shows the composer while the list loads", null, undefined, null],
    ["a string is kept when the list carries it", "b", list, "b"],
    ["a string gone from the list falls back to the first", "x", list, "a"],
    ["absent shows the latest, or null on an empty list", undefined, [], null],
  ])("%s", (_name, choice, sessions, expected) => {
    expect(resolveActiveSession(choice, sessions)).toBe(expected)
  })

  it("absent shows the latest session", () => {
    expect(resolveActiveSession(undefined, list)).toBe("a")
  })
})

describe("persistence", () => {
  beforeEach(() => {
    useActiveSessions.setState(useActiveSessions.getInitialState())
    localStorage.clear()
    bindUser(ME.id)
  })

  it("writes only the sessions under its own key", () => {
    store().setActiveSession("p1", "s1")
    expect(JSON.parse(localStorage.getItem(`pypsa-assistant-sessions:${ME.id}`)!).state).toEqual({
      activeSessions: { p1: "s1" },
    })
  })

  it("writes a null choice", () => {
    store().startNewChat("p1")
    expect(JSON.parse(localStorage.getItem(`pypsa-assistant-sessions:${ME.id}`)!).state).toEqual({
      activeSessions: { p1: null },
    })
  })

  it("parseSessions keeps null and drops non-strings and empty strings", () => {
    expect(parseSessions({ activeSessions: { p1: "s1", p2: null, p3: 7, p4: "" } })).toEqual({
      activeSessions: { p1: "s1", p2: null },
    })
  })

  it("hydration keeps string ids", async () => {
    localStorage.setItem(
      `pypsa-assistant-sessions:${ME.id}`,
      JSON.stringify({ state: { activeSessions: { p1: "s1", p2: 7 } }, version: 0 }),
    )
    await useActiveSessions.persist.rehydrate()
    expect(store().activeSessions).toEqual({ p1: "s1" })
  })

  it("parseSessions drops a corrupt blob", () => {
    expect(parseSessions({ activeSessions: [1, 2] })).toEqual({ activeSessions: {} })
    expect(parseSessions(null)).toEqual({ activeSessions: {} })
  })
})

describe("focusing a message", () => {
  const scrollIntoView = vi.fn()

  beforeEach(() => {
    useActiveSessions.setState({ activeSessions: {}, focusMessage: {} })
    Element.prototype.scrollIntoView = scrollIntoView
    scrollIntoView.mockClear()
  })
  afterEach(() => {
    document.body.innerHTML = ""
  })

  it("selects the session and records the target", () => {
    requestMessageFocus("p1", "s1", "m1")
    expect(store().activeSessions).toEqual({ p1: "s1" })
    expect(store().focusMessage).toEqual({ p1: { sessionId: "s1", messageId: "m1" } })
  })

  it("scrolls to the message once it is on screen and clears the request", () => {
    document.body.innerHTML = '<div data-message-id="m1"></div>'
    requestMessageFocus("p1", "s1", "m1")
    renderHook(() => useFocusedMessage("p1", "s1", {}))
    expect(scrollIntoView).toHaveBeenCalledOnce()
    expect(store().focusMessage).toEqual({})
  })

  it("waits for another session and for the message to render", async () => {
    const http = stubFetch()
    const answer = vi.fn(() => session({ messages: [assistantMessage({ id: "m1" })] }))
    http.route("/api/v1/agent/sessions/s1", answer)
    requestMessageFocus("p1", "s1", "m1")
    renderHook(() => useFocusedMessage("p1", "s2", {}))
    expect(http.requests).toHaveLength(0)
    const { rerender } = renderHook(({ view }) => useFocusedMessage("p1", "s1", view), {
      initialProps: { view: {} },
    })
    await waitFor(() => expect(answer).toHaveBeenCalledOnce())
    expect(scrollIntoView).not.toHaveBeenCalled()
    expect(store().focusMessage.p1).toBeDefined()

    document.body.innerHTML = '<div data-message-id="m1"></div>'
    rerender({ view: {} })
    expect(scrollIntoView).toHaveBeenCalledOnce()
    expect(store().focusMessage).toEqual({})
  })

  it("drops the request with a notice when a regenerate replaced the message", async () => {
    const http = stubFetch()
    http.route("/api/v1/agent/sessions/s1", session({ messages: [assistantMessage({ id: "m2" })] }))
    requestMessageFocus("p1", "s1", "m1")
    renderHook(() => useFocusedMessage("p1", "s1", {}))
    await waitFor(() => expect(store().focusMessage).toEqual({}))
    expect(scrollIntoView).not.toHaveBeenCalled()
    expect(toasts()).toEqual([{ kind: "info", message: "The chat no longer shows this message." }])
  })
})
