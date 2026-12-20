import { fireEvent, render } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { useInspectorKeys } from "./use-inspector-keys"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({ useIsMobile: () => mobile.value }))
const toggle = vi.hoisted(() => vi.fn())
vi.mock("./actions", () => ({ toggleInspector: toggle }))

function Host() {
  useInspectorKeys()
  return <textarea data-testid="ta" />
}

const mod = isMac ? { metaKey: true } : { ctrlKey: true }

describe("useInspectorKeys", () => {
  beforeEach(() => {
    mobile.value = false
    toggle.mockClear()
  })

  it("toggles on Mod+I and prevents default", () => {
    render(<Host />)
    const ev = new KeyboardEvent("keydown", {
      key: "i",
      ...mod,
      cancelable: true,
      bubbles: true,
    })
    window.dispatchEvent(ev)
    expect(toggle).toHaveBeenCalledTimes(1)
    expect(ev.defaultPrevented).toBe(true)
  })

  it("toggles from a text field", () => {
    const { getByTestId } = render(<Host />)
    fireEvent.keyDown(getByTestId("ta"), { key: "i", ...mod })
    expect(toggle).toHaveBeenCalledTimes(1)
  })

  it("ignores key repeat but still prevents default", () => {
    render(<Host />)
    const ev = new KeyboardEvent("keydown", {
      key: "i",
      ...mod,
      repeat: true,
      cancelable: true,
      bubbles: true,
    })
    window.dispatchEvent(ev)
    expect(toggle).not.toHaveBeenCalled()
    expect(ev.defaultPrevented).toBe(true)
  })

  it("ignores other modifiers and the bare key", () => {
    render(<Host />)
    fireEvent.keyDown(window, { key: "i" })
    fireEvent.keyDown(window, { key: "i", ...mod, shiftKey: true })
    fireEvent.keyDown(window, { key: "i", ...mod, altKey: true })
    expect(toggle).not.toHaveBeenCalled()
  })

  it("stands aside inside a contenteditable", () => {
    const { container } = render(<Host />)
    const editable = document.createElement("div")
    Object.defineProperty(editable, "isContentEditable", { value: true })
    container.append(editable)
    const ev = new KeyboardEvent("keydown", {
      key: "i",
      ...mod,
      cancelable: true,
      bubbles: true,
    })
    editable.dispatchEvent(ev)
    expect(toggle).not.toHaveBeenCalled()
    expect(ev.defaultPrevented).toBe(false)
  })

  it("is inert on mobile", () => {
    mobile.value = true
    render(<Host />)
    fireEvent.keyDown(window, { key: "i", ...mod })
    expect(toggle).not.toHaveBeenCalled()
  })
})
