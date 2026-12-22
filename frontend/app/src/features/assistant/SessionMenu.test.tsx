/**
 * The session Rename/Delete menu with icons, Delete last, red and below a separator.
 */
import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { renderApp } from "@/test/query-harness"
import { SessionMenu } from "./SessionMenu"

async function openMenu() {
  renderApp(
    <SessionMenu
      session={{ id: "s1", name: "Chat", updated_at: "2026-01-01T00:00:00Z" }}
      trigger={<button>Options</button>}
      onRename={() => {}}
    />,
  )
  await userEvent.click(screen.getByRole("button", { name: "Options" }))
  return screen.findByRole("menu")
}

describe("SessionMenu", () => {
  it("lists Delete last, after a separator", async () => {
    const menu = await openMenu()
    const items = within(menu).getAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual(["Rename", "Delete"])
    const separator = within(menu).getByRole("separator")
    expect(
      separator.compareDocumentPosition(items[1]) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(
      separator.compareDocumentPosition(items[0]) & Node.DOCUMENT_POSITION_PRECEDING,
    ).toBeTruthy()
  })

  it("gives every item an icon", async () => {
    const menu = await openMenu()
    for (const item of within(menu).getAllByRole("menuitem"))
      expect(item.querySelector("svg")).not.toBeNull()
  })
})
