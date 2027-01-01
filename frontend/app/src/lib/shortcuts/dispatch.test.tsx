import { act, fireEvent, render } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { ShortcutHost, useShortcut } from "./dispatch"
import { SHORTCUT_IDS, type FocusContext, type ShortcutId } from "./registry"
import { useShortcutStore } from "./store"

const mod = isMac ? { metaKey: true } : { ctrlKey: true }

function Probe({
  id,
  handler,
  enabled,
  contexts,
}: {
  id: ShortcutId
  handler: () => void
  enabled?: boolean
  contexts?: readonly FocusContext[]
}) {
  useShortcut(id, handler, enabled, contexts)
  return null
}

function setup(id: ShortcutId, handler: () => void, enabled?: boolean) {
  return render(
    <>
      <ShortcutHost />
      <Probe id={id} handler={handler} enabled={enabled} />
      <textarea data-testid="ta" />
      <div data-slot="ai-prompt-input">
        <textarea data-testid="composer" />
      </div>
    </>,
  )
}

const press = (target: EventTarget, init: KeyboardEventInit) => {
  const ev = new KeyboardEvent("keydown", { cancelable: true, bubbles: true, ...init })
  target.dispatchEvent(ev)
  return ev
}

describe("ShortcutHost", () => {
  beforeEach(() => {
    localStorage.clear()
    useShortcutStore.setState({ overrides: {}, recording: false })
  })

  it("runs the handler on its binding and prevents default", () => {
    const h = vi.fn()
    setup("chat.toggle", h)
    const ev = press(window, { key: "j", ...mod })
    expect(h).toHaveBeenCalledTimes(1)
    expect(ev.defaultPrevented).toBe(true)
  })

  it("skips a keydown another listener already claimed", () => {
    const h = vi.fn()
    setup("chat.toggle", h)
    const claim = (e: KeyboardEvent) => e.preventDefault()
    document.addEventListener("keydown", claim)
    press(document.body, { key: "j", ...mod })
    document.removeEventListener("keydown", claim)
    expect(h).not.toHaveBeenCalled()
  })

  it("leaves keys without a live handler alone", () => {
    const h = vi.fn()
    setup("chat.toggle", h)
    const ev = press(window, { key: "i", ...mod })
    expect(h).not.toHaveBeenCalled()
    expect(ev.defaultPrevented).toBe(false)
  })

  it("ignores other modifiers on the key", () => {
    const h = vi.fn()
    setup("chat.toggle", h)
    press(window, { key: "j", shiftKey: true, ...mod })
    press(window, { key: "j", altKey: true, ...mod })
    expect(h).not.toHaveBeenCalled()
  })

  it("honours the contexts of the shortcut", () => {
    const outside = vi.fn()
    const global = vi.fn()
    const { getByTestId } = render(
      <>
        <ShortcutHost />
        <Probe id="group.new" handler={outside} />
        <Probe id="chat.toggle" handler={global} />
        <textarea data-testid="ta" />
      </>,
    )
    press(getByTestId("ta"), { key: "g", altKey: true })
    expect(outside).not.toHaveBeenCalled()
    press(getByTestId("ta"), { key: "j", ...mod })
    expect(global).toHaveBeenCalledTimes(1)
    press(window, { key: "g", altKey: true })
    expect(outside).toHaveBeenCalledTimes(1)
  })

  it("runs Alt+G on the Mac's © press outside a field and leaves it to a textarea", () => {
    const h = vi.fn()
    const { getByTestId } = setup("group.new", h)
    const typed = press(getByTestId("ta"), { key: "©", code: "KeyG", altKey: true })
    expect(h).not.toHaveBeenCalled()
    expect(typed.defaultPrevented).toBe(false)
    press(window, { key: "©", code: "KeyG", altKey: true })
    expect(h).toHaveBeenCalledTimes(1)
  })

  it("lets a text field keep Mod+I in a plain input but not in the composer", () => {
    const h = vi.fn()
    const { getByTestId } = setup("inspector.toggle", h)
    press(getByTestId("ta"), { key: "i", ...mod })
    expect(h).not.toHaveBeenCalled()
    press(getByTestId("composer"), { key: "i", ...mod })
    expect(h).toHaveBeenCalledTimes(1)
  })

  it("takes a context override from the registration", () => {
    const h = vi.fn()
    const { getByTestId } = render(
      <>
        <ShortcutHost />
        <Probe id="palette.open" handler={h} contexts={["outside", "composer", "field"]} />
        <textarea data-testid="ta" />
      </>,
    )
    press(getByTestId("ta"), { key: "k", ...mod })
    expect(h).toHaveBeenCalledTimes(1)
  })

  it("lets the latest registration win and falls back when it unmounts", () => {
    const a = vi.fn()
    const b = vi.fn()
    render(
      <>
        <ShortcutHost />
        <Probe id="chat.toggle" handler={a} />
      </>,
    )
    const second = render(<Probe id="chat.toggle" handler={b} />)
    press(window, { key: "j", ...mod })
    expect(b).toHaveBeenCalledTimes(1)
    expect(a).not.toHaveBeenCalled()
    second.unmount()
    press(window, { key: "j", ...mod })
    expect(a).toHaveBeenCalledTimes(1)
  })

  it("is inert when disabled and after unmount", () => {
    const h = vi.fn()
    const { rerender, unmount } = setup("chat.toggle", h, false)
    press(window, { key: "j", ...mod })
    expect(h).not.toHaveBeenCalled()
    rerender(
      <>
        <ShortcutHost />
        <Probe id="chat.toggle" handler={h} enabled />
      </>,
    )
    press(window, { key: "j", ...mod })
    expect(h).toHaveBeenCalledTimes(1)
    unmount()
    press(window, { key: "j", ...mod })
    expect(h).toHaveBeenCalledTimes(1)
  })

  it("calls the latest handler without re-registering", () => {
    const a = vi.fn()
    const b = vi.fn()
    const { rerender } = render(
      <>
        <ShortcutHost />
        <Probe id="chat.toggle" handler={a} />
      </>,
    )
    rerender(
      <>
        <ShortcutHost />
        <Probe id="chat.toggle" handler={b} />
      </>,
    )
    press(window, { key: "j", ...mod })
    expect(a).not.toHaveBeenCalled()
    expect(b).toHaveBeenCalledTimes(1)
  })

  it("runs a held key once but still claims it, unless the shortcut repeats", () => {
    const once = vi.fn()
    const again = vi.fn()
    render(
      <>
        <ShortcutHost />
        <Probe id="chat.toggle" handler={once} />
        <Probe id="tab.next" handler={again} />
      </>,
    )
    const ev = press(window, { key: "j", repeat: true, ...mod })
    expect(once).not.toHaveBeenCalled()
    expect(ev.defaultPrevented).toBe(true)
    press(window, { key: "ArrowRight", altKey: true, repeat: true, ...mod })
    expect(again).toHaveBeenCalledTimes(1)
  })

  it("stays inert while recording or composing", () => {
    const h = vi.fn()
    setup("chat.toggle", h)
    useShortcutStore.getState().setRecording(true)
    press(window, { key: "j", ...mod })
    useShortcutStore.getState().setRecording(false)
    press(window, { key: "j", isComposing: true, ...mod })
    expect(h).not.toHaveBeenCalled()
  })

  it("follows a rebinding", () => {
    const h = vi.fn()
    setup("chat.toggle", h)
    act(() => useShortcutStore.getState().setBinding("local", "chat.toggle", "Mod+Shift+J"))
    fireEvent.keyDown(window, { key: "j", ...mod })
    expect(h).not.toHaveBeenCalled()
    fireEvent.keyDown(window, { key: "J", shiftKey: true, ...mod })
    expect(h).toHaveBeenCalledTimes(1)
  })
})

describe("the default shortcuts", () => {
  beforeEach(() => {
    localStorage.clear()
    useShortcutStore.setState({ overrides: {}, recording: false })
  })

  type Where = "window" | "composer" | "input" | "editable"
  const ALL: Where[] = ["window", "composer", "input", "editable"]
  const OUTSIDE_OR_COMPOSER: Where[] = ["window", "composer"]
  const OUTSIDE: Where[] = ["window"]

  // Each default key with the places it fires, the rest being where it stays silent.
  const TABLE: [ShortcutId, KeyboardEventInit, Where[]][] = [
    ["palette.open", { key: "k", ...mod }, OUTSIDE_OR_COMPOSER],
    ["agent.stop", { key: "Escape" }, OUTSIDE_OR_COMPOSER],
    ["shortcuts.list", { key: "/", ...mod }, ALL],
    ["page.print", { key: "p", ...mod }, ALL],
    ["chat.new", { key: "O", shiftKey: true, ...mod }, ALL],
    ["composer.focus", { key: "Escape", shiftKey: true }, ALL],
    ["composer.focusSlash", { key: "/" }, OUTSIDE],
    ["group.new", { key: "g", altKey: true }, OUTSIDE],
    ["tab.close", { key: "w", altKey: true }, OUTSIDE],
    ["tab.prev", { key: "ArrowLeft", altKey: true, ...mod }, ALL],
    ["tab.next", { key: "ArrowRight", altKey: true, ...mod }, ALL],
    ["layout.undo", { key: "z", ...mod }, OUTSIDE],
    ["layout.redo", { key: "Z", shiftKey: true, ...mod }, OUTSIDE],
    ["chat.toggle", { key: "j", ...mod }, ALL],
    ["inspector.toggle", { key: "i", ...mod }, OUTSIDE_OR_COMPOSER],
  ]

  it("covers every shortcut", () => {
    expect(TABLE.map(([id]) => id).sort()).toEqual([...SHORTCUT_IDS].sort())
  })

  it.each(TABLE)("%s fires where it applies and stays silent elsewhere", (id, init, fires) => {
    const h = vi.fn()
    const { getByTestId } = render(
      <>
        <ShortcutHost />
        <Probe id={id} handler={h} />
        <input data-testid="input" />
        <div data-testid="editable" contentEditable="true" suppressContentEditableWarning />
        <div data-slot="ai-prompt-input">
          <textarea data-testid="composer" />
        </div>
      </>,
    )
    const target = (w: Where): EventTarget => (w === "window" ? window : getByTestId(w))
    for (const w of ALL) {
      h.mockClear()
      press(target(w), init)
      expect(h, `${id} in ${w}`).toHaveBeenCalledTimes(fires.includes(w) ? 1 : 0)
    }
  })
})
