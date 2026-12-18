/** The admin action slot: a section's action lands in the header target, and a missing provider fails loudly. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { AdminAction, AdminActionSlot, AdminActionTarget } from "./action-slot"

describe("AdminAction", () => {
  it("portals its children into the header target", async () => {
    render(
      <AdminActionSlot>
        <header data-testid="header">
          <AdminActionTarget />
        </header>
        <AdminAction>
          <button type="button">Create user</button>
        </AdminAction>
      </AdminActionSlot>,
    )
    const button = await screen.findByRole("button", { name: "Create user" })
    expect(screen.getByTestId("header")).toContainElement(button)
  })

  it("throws when rendered outside AdminActionSlot", () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => render(<AdminAction>x</AdminAction>)).toThrow(/AdminActionSlot/)
  })

  it("throws when the target is rendered outside AdminActionSlot", () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => render(<AdminActionTarget />)).toThrow(/AdminActionSlot/)
  })
})
