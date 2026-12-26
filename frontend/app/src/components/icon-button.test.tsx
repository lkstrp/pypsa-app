/** `label` doubles as the accessible name and the tooltip text, with a bound shortcut rendered as a real `<kbd>`. */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Search } from "lucide-react"
import { describe, expect, it, vi } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { IconButton } from "./icon-button"

const setup = (ui: React.ReactElement) => render(<TooltipProvider>{ui}</TooltipProvider>)

/** The popup is portalled out of the render container, so go through the document. */
const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')

const hover = async (name: string) => {
  await userEvent.hover(screen.getByRole("button", { name }))
  await waitFor(() => expect(tooltip()).not.toBeNull())
  return tooltip()!
}

describe("IconButton", () => {
  it("shows the label on hover", async () => {
    setup(
      <IconButton label="Search commands">
        <Search />
      </IconButton>,
    )
    expect(tooltip()).toBeNull()
    const shown = await hover("Search commands")
    expect(shown).toHaveTextContent("Search commands")
    expect(shown.querySelector("kbd")).toBeNull()
  })

  it("renders a bound shortcut as a kbd inside the tooltip", async () => {
    setup(
      <IconButton label="Search commands" shortcut="⌘K">
        <Search />
      </IconButton>,
    )
    expect((await hover("Search commands")).querySelector("kbd")).toHaveTextContent("⌘K")
  })

  it("passes the click and the button props through", async () => {
    const onClick = vi.fn()
    setup(
      <IconButton label="Dismiss" onClick={onClick} aria-pressed>
        <Search />
      </IconButton>,
    )
    const button = screen.getByRole("button", { name: "Dismiss" })
    expect(button).toHaveAttribute("aria-pressed", "true")
    await userEvent.click(button)
    expect(onClick).toHaveBeenCalledOnce()
  })
})
