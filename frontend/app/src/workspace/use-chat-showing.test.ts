/** The chat's showing state: the hide preference above `md`, the mobile view below. */
import { renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { DEFAULT_FRAME } from "./layout/persistence"
import { useLayoutStore } from "./layout/store"
import { useChatShowing } from "./use-chat-showing"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({ useIsMobile: () => mobile.value }))

const setView = (mobileView: "editor" | "chat") =>
  useLayoutStore.setState((s) => ({ frame: { ...s.frame, mobileView } }))

const setHidden = (chatHidden: boolean) =>
  useLayoutStore.setState((s) => ({ frame: { ...s.frame, chatHidden } }))

describe("useChatShowing", () => {
  beforeEach(() => {
    mobile.value = false
    useLayoutStore.setState({ frame: DEFAULT_FRAME, chatOnly: false })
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

  it("follows the mobile view below md and ignores the hide preference", () => {
    mobile.value = true
    setHidden(true)
    setView("editor")
    expect(renderHook(() => useChatShowing()).result.current).toBe(false)
    setView("chat")
    expect(renderHook(() => useChatShowing()).result.current).toBe(true)
  })
})
