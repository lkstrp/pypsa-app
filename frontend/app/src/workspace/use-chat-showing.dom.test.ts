/** The chat's showing state: the hide preference above `md`, the mobile view below. */
import { act, renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { DEFAULT_FRAME } from "./layout/persistence"
import { useLayoutStore } from "./layout/store"
import { useChatShowing } from "./use-chat-showing"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({
  useIsMobile: () => mobile.value,
  isMobileViewport: () => mobile.value,
}))

const setView = (mobileView: "editor" | "chat") =>
  useLayoutStore.setState((s) => ({ frame: { ...s.frame, mobileView } }))

const setHidden = (chatHidden: boolean) =>
  useLayoutStore.setState((s) => ({ frame: { ...s.frame, chatHidden } }))

describe("useChatShowing", () => {
  beforeEach(() => {
    mobile.value = false
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    useLayoutStore.setState({ frame: DEFAULT_FRAME })
  })

  it("is true above md unless hidden, whatever the mobile view", () => {
    setView("editor")
    expect(renderHook(() => useChatShowing()).result.current).toBe(true)
    setView("chat")
    expect(renderHook(() => useChatShowing()).result.current).toBe(true)
    setHidden(true)
    expect(renderHook(() => useChatShowing()).result.current).toBe(false)
  })

  it("is true in chat-only even when hidden", () => {
    setHidden(true)
    useLayoutStore.setState({ chatOnly: true })
    expect(renderHook(() => useChatShowing()).result.current).toBe(true)
  })

  it("is false while the window closes the chat, and true while it floats", () => {
    const width = window.innerWidth
    window.innerWidth = 800
    try {
      useLayoutStore.getState().setActiveProject("p1")
      useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "p1" })
      const { result } = renderHook(() => useChatShowing())
      expect(result.current).toBe(false)
      act(() => useLayoutStore.getState().setFloating({ chat: true }))
      expect(result.current).toBe(true)
    } finally {
      window.innerWidth = width
    }
  })

  it("follows the mobile view below md and ignores the hide preference", () => {
    mobile.value = true
    setHidden(true)
    setView("editor")
    expect(renderHook(() => useChatShowing()).result.current).toBe(false)
    setView("chat")
    expect(renderHook(() => useChatShowing()).result.current).toBe(true)
  })
})
