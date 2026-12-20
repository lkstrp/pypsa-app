import { fireEvent, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { DEFAULT_FRAME, useLayoutStore } from "@/workspace"
import { useChatKeys } from "./use-chat-keys"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({ useIsMobile: () => mobile.value }))

function Host() {
  useChatKeys()
  return <textarea data-testid="ta" />
}

const mod = isMac ? { metaKey: true } : { ctrlKey: true }
const hidden = () => useLayoutStore.getState().frame.chatHidden

describe("useChatKeys", () => {
  beforeEach(() => {
    mobile.value = false
    useLayoutStore.setState({ frame: { ...DEFAULT_FRAME }, chatOnly: false })
  })
  afterEach(() => useLayoutStore.setState({ frame: { ...DEFAULT_FRAME }, chatOnly: false }))

  it("toggles on Mod+J and prevents default", () => {
    render(<Host />)
    const ev = new KeyboardEvent("keydown", { key: "j", ...mod, cancelable: true, bubbles: true })
    window.dispatchEvent(ev)
    expect(hidden()).toBe(true)
    expect(ev.defaultPrevented).toBe(true)
    fireEvent.keyDown(window, { key: "j", ...mod })
    expect(hidden()).toBe(false)
  })

  it("toggles from a focused textarea", () => {
    const { getByTestId } = render(<Host />)
    const ta = getByTestId("ta")
    ta.focus()
    fireEvent.keyDown(ta, { key: "j", ...mod })
    expect(hidden()).toBe(true)
  })

  it("ignores Mod+Shift+J and Alt+Mod+J", () => {
    render(<Host />)
    fireEvent.keyDown(window, { key: "J", shiftKey: true, ...mod })
    fireEvent.keyDown(window, { key: "j", altKey: true, ...mod })
    expect(hidden()).toBe(false)
  })

  it("ignores auto-repeat while Mod+J is held, still claiming the key", () => {
    render(<Host />)
    fireEvent.keyDown(window, { key: "j", ...mod })
    const ev = new KeyboardEvent("keydown", {
      key: "j",
      ...mod,
      repeat: true,
      cancelable: true,
      bubbles: true,
    })
    window.dispatchEvent(ev)
    expect(hidden()).toBe(true)
    expect(ev.defaultPrevented).toBe(true)
  })

  it("does nothing in chat-only", () => {
    useLayoutStore.setState({ chatOnly: true })
    render(<Host />)
    fireEvent.keyDown(window, { key: "j", ...mod })
    expect(hidden()).toBe(false)
  })

  it("does nothing below md", () => {
    mobile.value = true
    render(<Host />)
    fireEvent.keyDown(window, { key: "j", ...mod })
    expect(hidden()).toBe(false)
  })
})
