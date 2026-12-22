import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { DEFS, SHORTCUT_IDS, formatBinding } from "@/lib/shortcuts/registry"
import { useShortcutStore } from "@/lib/shortcuts/store"
import { AuthContext, type AuthState } from "@/lib/stores/auth"
import { useDialogStore } from "@/lib/stores/dialogs"
import { ShortcutListDialog } from "./ShortcutListDialog"
import "@/test/jsdom-shims"

beforeEach(() => {
  localStorage.clear()
  useShortcutStore.setState({ overrides: {}, recording: false })
  useDialogStore.setState({ open: null })
})

function setup() {
  return render(
    <AuthContext.Provider value={{ user: { id: "u1" } } as AuthState}>
      <ShortcutListDialog request={{ kind: "shortcuts" }} onOpenChange={() => {}} />
    </AuthContext.Provider>,
  )
}

describe("ShortcutListDialog", () => {
  it("lists every group and each shortcut's label", () => {
    setup()
    const groups = [...new Set(SHORTCUT_IDS.map((id) => DEFS[id].group))]
    const headings = screen.getAllByRole("heading").map((h) => h.textContent)
    expect(headings).toEqual(["Keyboard shortcuts", ...groups])
    for (const id of SHORTCUT_IDS) {
      expect(screen.getAllByText(DEFS[id].label).length).toBeGreaterThan(0)
    }
    expect(screen.getAllByRole("listitem")).toHaveLength(SHORTCUT_IDS.length)
  })

  it("shows an override and Not set for an unbound shortcut", () => {
    useShortcutStore.getState().setBinding("u1", "chat.toggle", "Mod+Shift+U")
    useShortcutStore.getState().setBinding("u1", "inspector.toggle", "")
    setup()
    const items = screen.getAllByRole("listitem")
    const of = (label: string) => items.find((li) => within(li).queryByText(label))!
    expect(
      within(of(DEFS["chat.toggle"].label)).getByText(formatBinding("Mod+Shift+U")),
    ).toBeInTheDocument()
    expect(within(of(DEFS["inspector.toggle"].label)).getByText("Not set")).toBeInTheDocument()
  })

  it("opens the Shortcuts section of Settings from Customize", async () => {
    const user = userEvent.setup()
    setup()
    await user.click(screen.getByRole("button", { name: "Customize" }))
    expect(useDialogStore.getState().open).toEqual({
      kind: "settings",
      section: "shortcuts",
    })
  })
})
