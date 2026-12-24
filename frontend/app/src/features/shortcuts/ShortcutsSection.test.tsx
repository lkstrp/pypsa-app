import { fireEvent, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { ShortcutHost, useShortcut } from "@/lib/shortcuts/dispatch"
import { DEFS, UNBOUND, formatBinding, type ShortcutId } from "@/lib/shortcuts/registry"
import { effectiveBindings, useShortcutStore } from "@/lib/shortcuts/store"
import { AuthContext, type AuthState } from "@/lib/stores/auth"
import { ShortcutsSection } from "./ShortcutsSection"

const ME = "u1"
const mod = isMac ? { metaKey: true } : { ctrlKey: true }

beforeEach(() => {
  localStorage.clear()
  useShortcutStore.setState({ overrides: {}, recording: false })
})

function setup() {
  return render(
    <AuthContext.Provider value={{ user: { id: ME } } as AuthState}>
      <ShortcutsSection />
    </AuthContext.Provider>,
  )
}

const row = (id: ShortcutId) => document.querySelector<HTMLElement>(`[data-shortcut="${id}"]`)!
const bindingButton = (id: ShortcutId) => within(row(id)).getByRole("button", { name: /^Rebind/ })
const bound = (id: ShortcutId) => effectiveBindings(ME)[id]

describe("ShortcutsSection", () => {
  it("lists every shortcut under its group with its binding", () => {
    setup()
    const groups = ["General", "Agent and chat", "Tabs and groups", "Layout"]
    expect(screen.getAllByRole("heading").map((h) => h.textContent)).toEqual(groups)
    expect(bindingButton("chat.toggle")).toHaveTextContent(formatBinding("Mod+J"))
  })

  it("records the next key and saves it, with reset appearing only for an override", async () => {
    const user = userEvent.setup()
    setup()
    expect(within(row("chat.toggle")).queryByRole("button", { name: /^Reset/ })).toBeNull()
    await user.click(bindingButton("chat.toggle"))
    expect(useShortcutStore.getState().recording).toBe(true)
    // A lone modifier keeps listening.
    fireEvent.keyDown(window, { key: "Shift", shiftKey: true })
    expect(useShortcutStore.getState().recording).toBe(true)
    fireEvent.keyDown(window, {
      key: "U",
      code: "KeyU",
      shiftKey: true,
      ...mod,
    })
    expect(bound("chat.toggle")).toBe("Mod+Shift+U")
    expect(useShortcutStore.getState().recording).toBe(false)
    expect(bindingButton("chat.toggle")).toHaveTextContent(formatBinding("Mod+Shift+U"))
  })

  it("cancels on a lone Escape and leaves the binding alone", async () => {
    const user = userEvent.setup()
    setup()
    await user.click(bindingButton("chat.toggle"))
    fireEvent.keyDown(window, { key: "Escape" })
    expect(useShortcutStore.getState().recording).toBe(false)
    expect(bound("chat.toggle")).toBe("Mod+J")
  })

  it("refuses a reserved binding inline", async () => {
    const user = userEvent.setup()
    setup()
    await user.click(bindingButton("chat.toggle"))
    fireEvent.keyDown(window, { key: "t", code: "KeyT", ...mod })
    expect(within(row("chat.toggle")).getByText("Reserved by the browser")).toBeInTheDocument()
    expect(bound("chat.toggle")).toBe("Mod+J")
  })

  it("refuses a bare typing key for a shortcut that fires in text fields", async () => {
    const user = userEvent.setup()
    setup()
    const keys = [
      { key: "j", code: "KeyJ" },
      { key: "J", code: "KeyJ", shiftKey: true },
      { key: "Tab", code: "Tab" },
      { key: "Backspace", code: "Backspace" },
      { key: "Enter", code: "Enter" },
      { key: "ArrowUp", code: "ArrowUp" },
    ]
    for (const e of keys) {
      await user.click(bindingButton("chat.toggle"))
      fireEvent.keyDown(window, e)
      expect(within(row("chat.toggle")).getByText(/needs a modifier/)).toBeInTheDocument()
      expect(bound("chat.toggle")).toBe("Mod+J")
    }
  })

  it("refuses a word-move or word-delete key for a shortcut that fires in text fields", async () => {
    const user = userEvent.setup()
    setup()
    const keys = [
      { key: "ArrowLeft", code: "ArrowLeft", altKey: true },
      { key: "Backspace", code: "Backspace", altKey: true },
      { key: "ArrowRight", code: "ArrowRight", ctrlKey: true },
      { key: "Backspace", code: "Backspace", ctrlKey: true },
    ]
    for (const e of keys) {
      await user.click(bindingButton("chat.toggle"))
      fireEvent.keyDown(window, e)
      expect(within(row("chat.toggle")).getByText(/needs a modifier/)).toBeInTheDocument()
      expect(bound("chat.toggle")).toBe("Mod+J")
    }
  })

  it("refuses an AltGr character and, on a Mac, an Option character for a shortcut that fires in text fields", async () => {
    const user = userEvent.setup()
    setup()
    await user.click(bindingButton("chat.toggle"))
    fireEvent.keyDown(window, {
      key: "@",
      code: "KeyQ",
      ctrlKey: true,
      altKey: true,
    })
    expect(within(row("chat.toggle")).getByText(/needs a modifier/)).toBeInTheDocument()
    expect(bound("chat.toggle")).toBe("Mod+J")

    await user.click(bindingButton("chat.toggle"))
    fireEvent.keyDown(window, { key: "@", code: "KeyL", altKey: true })
    if (isMac) expect(bound("chat.toggle")).toBe("Mod+J")
    else expect(bound("chat.toggle")).toBe("Alt+L")
  })

  it("takes a bare key for a shortcut that fires only outside text fields", async () => {
    const user = userEvent.setup()
    setup()
    await user.click(bindingButton("composer.focusSlash"))
    fireEvent.keyDown(window, { key: "q", code: "KeyQ" })
    expect(bound("composer.focusSlash")).toBe("Q")
  })

  it.each([false, true])("refuses Tab and keeps it moving the focus (shift: %s)", async (shift) => {
    const user = userEvent.setup()
    const close = vi.fn()
    function CloseTab() {
      useShortcut("tab.close", close)
      return null
    }
    render(
      <AuthContext.Provider value={{ user: { id: ME } } as AuthState}>
        <ShortcutHost />
        <CloseTab />
        <ShortcutsSection />
      </AuthContext.Provider>,
    )
    bindingButton("tab.close").focus()
    await user.keyboard("{Enter}")
    expect(useShortcutStore.getState().recording).toBe(true)
    await user.tab({ shift })
    expect(bound("tab.close")).toBe("Alt+W")
    expect(within(row("tab.close")).getByText("Reserved by the browser")).toBeInTheDocument()
    expect(bindingButton("tab.close")).toHaveFocus()
    await user.tab({ shift })
    expect(close).not.toHaveBeenCalled()
    expect(bindingButton(shift ? "group.new" : "tab.prev")).toHaveFocus()
  })

  it.each([false, true])(
    "refuses Option+Tab, which moves the focus in Safari (shift: %s)",
    async (shiftKey) => {
      const user = userEvent.setup()
      setup()
      await user.click(bindingButton("tab.close"))
      fireEvent.keyDown(window, { key: "Tab", code: "Tab", altKey: true, shiftKey })
      expect(within(row("tab.close")).getByText("Reserved by the browser")).toBeInTheDocument()
      expect(bound("tab.close")).toBe("Alt+W")
    },
  )

  it("offers Replace on a conflict, and Replace unbinds the other", async () => {
    const user = userEvent.setup()
    setup()
    await user.click(bindingButton("inspector.toggle"))
    fireEvent.keyDown(window, { key: "j", code: "KeyJ", ...mod })
    const r = row("inspector.toggle")
    expect(
      within(r).getByText(
        `${formatBinding("Mod+J")} is already used by ${DEFS["chat.toggle"].label}`,
      ),
    ).toBeInTheDocument()
    expect(bound("inspector.toggle")).toBe("Mod+I")
    expect(bindingButton("inspector.toggle")).toHaveTextContent(formatBinding("Mod+J"))
    await user.click(within(r).getByRole("button", { name: "Replace" }))
    expect(bound("inspector.toggle")).toBe("Mod+J")
    expect(bound("chat.toggle")).toBe(UNBOUND)
    expect(bindingButton("chat.toggle")).toHaveTextContent("Not set")
  })

  it("gives every shortcut a distinct label", () => {
    const labels = Object.values(DEFS).map((d) => d.label)
    expect(new Set(labels).size).toBe(labels.length)
  })

  it("keeps both on Cancel of a conflict", async () => {
    const user = userEvent.setup()
    setup()
    await user.click(bindingButton("inspector.toggle"))
    fireEvent.keyDown(window, { key: "j", code: "KeyJ", ...mod })
    await user.click(within(row("inspector.toggle")).getByRole("button", { name: "Cancel" }))
    expect(bound("inspector.toggle")).toBe("Mod+I")
    expect(bound("chat.toggle")).toBe("Mod+J")
  })

  it("resets one binding to its default, and all of them", async () => {
    const user = userEvent.setup()
    useShortcutStore.getState().setBinding(ME, "chat.toggle", "Mod+Shift+U")
    useShortcutStore.getState().setBinding(ME, "inspector.toggle", UNBOUND)
    setup()
    await user.click(within(row("chat.toggle")).getByRole("button", { name: /^Reset/ }))
    expect(bound("chat.toggle")).toBe("Mod+J")
    await user.click(screen.getByRole("button", { name: "Reset all" }))
    expect(bound("inspector.toggle")).toBe("Mod+I")
  })

  it("asks before a reset lands on a binding another shortcut took", async () => {
    const user = userEvent.setup()
    useShortcutStore.getState().setBinding(ME, "chat.toggle", UNBOUND)
    useShortcutStore.getState().setBinding(ME, "inspector.toggle", "Mod+J")
    setup()
    const r = row("chat.toggle")
    await user.click(within(r).getByRole("button", { name: /^Reset/ }))
    expect(
      within(r).getByText(
        `${formatBinding("Mod+J")} is already used by ${DEFS["inspector.toggle"].label}`,
      ),
    ).toBeInTheDocument()
    expect(bound("chat.toggle")).toBe(UNBOUND)
    await user.click(within(r).getByRole("button", { name: "Cancel" }))
    expect(bound("chat.toggle")).toBe(UNBOUND)
    await user.click(within(r).getByRole("button", { name: /^Reset/ }))
    await user.click(within(r).getByRole("button", { name: "Replace" }))
    expect(bound("chat.toggle")).toBe("Mod+J")
    expect(bound("inspector.toggle")).toBe(UNBOUND)
  })

  it("gives each group section a valid id without spaces", () => {
    setup()
    const heading = screen.getByRole("heading", { name: "Agent and chat" })
    expect(heading.id).not.toMatch(/\s/)
    expect(screen.getByRole("region", { name: "Agent and chat" })).toBeInTheDocument()
  })

  it("lets the host go live again when it unmounts mid-recording", async () => {
    const user = userEvent.setup()
    const { unmount } = setup()
    await user.click(bindingButton("chat.toggle"))
    unmount()
    expect(useShortcutStore.getState().recording).toBe(false)
  })
})
