import { render } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { AuthContext, type AuthState } from "@/lib/stores/auth"
import { ShortcutHost, useShortcut } from "./dispatch"
import { DEFS, UNBOUND } from "./registry"
import { effectiveBindings, useShortcutStore } from "./store"

const mod = isMac ? { metaKey: true } : { ctrlKey: true }

function Probe({ handler }: { handler: () => void }) {
  useShortcut("chat.toggle", handler)
  return null
}

function mountAs(id: string, handler: () => void) {
  return render(
    <AuthContext.Provider value={{ user: { id } } as AuthState}>
      <ShortcutHost />
      <Probe handler={handler} />
    </AuthContext.Provider>,
  )
}

const press = (init: KeyboardEventInit) =>
  document.body.dispatchEvent(
    new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init }),
  )

const reset = () => {
  localStorage.clear()
  useShortcutStore.setState({ overrides: {}, recording: false })
}

describe("shortcut store", () => {
  beforeEach(reset)

  it("merges the defaults with a user's overrides", () => {
    useShortcutStore.getState().setBinding("u1", "chat.toggle", "Mod+Shift+J")
    expect(effectiveBindings("u1")["chat.toggle"]).toBe("Mod+Shift+J")
    expect(effectiveBindings("u1")["inspector.toggle"]).toBe(DEFS["inspector.toggle"].binding)
    expect(effectiveBindings("u2")["chat.toggle"]).toBe(DEFS["chat.toggle"].binding)
  })

  it("resets one binding and all of them", () => {
    const s = useShortcutStore.getState()
    s.setBinding("u1", "chat.toggle", "Mod+Shift+J")
    s.setBinding("u1", "inspector.toggle", "Mod+Shift+I")
    s.reset("u1", "chat.toggle")
    expect(effectiveBindings("u1")["chat.toggle"]).toBe("Mod+J")
    expect(effectiveBindings("u1")["inspector.toggle"]).toBe("Mod+Shift+I")
    s.resetAll("u1")
    expect(useShortcutStore.getState().overrides.u1).toBeUndefined()
  })

  it("survives reload and keeps other users on the default", () => {
    useShortcutStore.getState().setBinding("u1", "chat.toggle", "Mod+Shift+J")
    // Clearing the live state writes through, so put the stored blob back as a reload finds it.
    const stored = localStorage.getItem("pypsa-shortcuts")!
    useShortcutStore.setState({ overrides: {} })
    localStorage.setItem("pypsa-shortcuts", stored)
    void useShortcutStore.persist.rehydrate()
    expect(effectiveBindings("u1")["chat.toggle"]).toBe("Mod+Shift+J")
    expect(effectiveBindings("u2")["chat.toggle"]).toBe("Mod+J")

    const handler = vi.fn()
    const first = mountAs("u1", handler)
    press({ key: "J", shiftKey: true, ...mod })
    expect(handler).toHaveBeenCalledTimes(1)
    press({ key: "j", ...mod })
    expect(handler).toHaveBeenCalledTimes(1)
    first.unmount()

    const other = vi.fn()
    mountAs("u2", other)
    press({ key: "j", ...mod })
    expect(other).toHaveBeenCalledTimes(1)
  })

  it("gives a user's own key precedence over another shortcut's default until it is reset", () => {
    const s = useShortcutStore.getState()
    s.setBinding("u1", "inspector.toggle", "Mod+J")
    expect(effectiveBindings("u1")["inspector.toggle"]).toBe("Mod+J")
    expect(effectiveBindings("u1")["chat.toggle"]).toBe(UNBOUND)
    expect(effectiveBindings("u2")["chat.toggle"]).toBe("Mod+J")
    expect(effectiveBindings("u2")["inspector.toggle"]).toBe("Mod+I")
    s.reset("u1", "inspector.toggle")
    expect(effectiveBindings("u1")["chat.toggle"]).toBe("Mod+J")
  })

  it("keeps a stored Mod+\\ on group.new through a reload", () => {
    localStorage.setItem(
      "pypsa-shortcuts",
      JSON.stringify({ state: { overrides: { u1: { "group.new": "Mod+\\" } } }, version: 0 }),
    )
    void useShortcutStore.persist.rehydrate()
    expect(effectiveBindings("u1")["group.new"]).toBe("Mod+\\")
  })

  it("leaves Alt+G on the shortcut a user gave it to", () => {
    useShortcutStore.getState().setBinding("u1", "chat.toggle", "Alt+G")
    expect(effectiveBindings("u1")["chat.toggle"]).toBe("Alt+G")
    expect(effectiveBindings("u1")["group.new"]).toBe(UNBOUND)
  })

  it("persists only the overrides", () => {
    useShortcutStore.getState().setRecording(true)
    useShortcutStore.getState().setBinding("u1", "chat.toggle", "Mod+Shift+J")
    const raw = JSON.parse(localStorage.getItem("pypsa-shortcuts")!)
    expect(Object.keys(raw.state)).toEqual(["overrides"])
  })

  it("drops unknown ids and invalid bindings when parsing", () => {
    localStorage.setItem(
      "pypsa-shortcuts",
      JSON.stringify({
        state: {
          overrides: {
            u1: {
              "chat.toggle": "Mod+Shift+J",
              "nope.id": "Mod+X",
              "tab.close": "Shift",
              "tab.next": 3,
            },
            u2: "junk",
          },
        },
        version: 0,
      }),
    )
    void useShortcutStore.persist.rehydrate()
    expect(useShortcutStore.getState().overrides).toEqual({ u1: { "chat.toggle": "Mod+Shift+J" } })
  })

  it("keeps an unbound shortcut through a reload and the host skips it", () => {
    useShortcutStore.getState().setBinding("u1", "chat.toggle", UNBOUND)
    const stored = localStorage.getItem("pypsa-shortcuts")!
    useShortcutStore.setState({ overrides: {} })
    localStorage.setItem("pypsa-shortcuts", stored)
    void useShortcutStore.persist.rehydrate()
    expect(effectiveBindings("u1")["chat.toggle"]).toBe(UNBOUND)

    const handler = vi.fn()
    mountAs("u1", handler)
    press({ key: "j", ...mod })
    press({ key: "" })
    expect(handler).not.toHaveBeenCalled()
  })
})
