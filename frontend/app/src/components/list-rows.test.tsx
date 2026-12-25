/**
 * The shared list primitives the workspace's side panels build on. These are the
 * pieces a renamed prop would silently break, the handler simply stopping firing,
 * with nothing for tsc to catch.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import { EmptyList, ErrorState, Row } from "./list-rows"

describe("Row", () => {
  it("renders label, icon and trailing content", () => {
    render(<Row label="Bus" icon={<span>ico</span>} trailing={<span>12</span>} />)
    expect(screen.getByText("Bus")).toBeInTheDocument()
    expect(screen.getByText("ico")).toBeInTheDocument()
    expect(screen.getByText("12")).toBeInTheDocument()
  })

  it("calls onClick", async () => {
    const onClick = vi.fn()
    render(<Row label="Bus" onClick={onClick} />)
    await userEvent.click(screen.getByRole("button"))
    expect(onClick).toHaveBeenCalledOnce()
  })

  it("calls onDoubleClick as well as onClick", async () => {
    const onDoubleClick = vi.fn()
    render(<Row label="Bus" onDoubleClick={onDoubleClick} />)
    await userEvent.dblClick(screen.getByRole("button"))
    expect(onDoubleClick).toHaveBeenCalledOnce()
  })

  it("activates on Enter and Space like a native button", async () => {
    const onClick = vi.fn()
    render(<Row label="Bus" onClick={onClick} />)
    screen.getByRole("button").focus()
    await userEvent.keyboard("{Enter}")
    await userEvent.keyboard(" ")
    expect(onClick).toHaveBeenCalledTimes(2)
  })

  it("leaves Enter on a trailing control to that control", async () => {
    const onClick = vi.fn()
    const onPin = vi.fn()
    render(
      <Row
        label="Bus"
        onClick={onClick}
        trailing={
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onPin()
            }}
          >
            Pin
          </button>
        }
      />,
    )
    screen.getByRole("button", { name: "Pin" }).focus()
    await userEvent.keyboard("{Enter}")
    expect(onClick).not.toHaveBeenCalled()
    expect(onPin).toHaveBeenCalledOnce()
  })

  it("marks the active row differently from an inactive one", () => {
    const { rerender } = render(<Row label="Bus" />)
    expect(screen.getByRole("button")).not.toHaveAttribute("aria-current")
    rerender(<Row label="Bus" active />)
    expect(screen.getByRole("button")).toHaveAttribute("aria-current", "true")
  })
})

describe("Row leading and menu", () => {
  const menu = (reveal?: boolean) => ({
    label: "Actions for Bus",
    reveal,
    content: <DropdownMenuItem>Rename</DropdownMenuItem>,
  })

  it("orders leading, icon and label", () => {
    render(<Row label="Bus" leading={<span>lead</span>} icon={<span>ico</span>} />)
    const lead = screen.getByText("lead")
    const ico = screen.getByText("ico")
    const label = screen.getByText("Bus")
    expect(lead.compareDocumentPosition(ico) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(ico.compareDocumentPosition(label) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it("opens the menu from a trigger named by its label", async () => {
    render(<Row label="Bus" menu={menu()} />)
    await userEvent.click(screen.getByRole("button", { name: "Actions for Bus" }))
    expect(await screen.findByRole("menuitem", { name: "Rename" })).toBeInTheDocument()
  })

  it("does not activate the row from the trigger", async () => {
    const onClick = vi.fn()
    render(<Row label="Bus" onClick={onClick} menu={menu()} />)
    const trigger = screen.getByRole("button", { name: "Actions for Bus" })
    await userEvent.click(trigger)
    await userEvent.keyboard("{Escape}")
    trigger.focus()
    await userEvent.keyboard("{Enter}")
    expect(onClick).not.toHaveBeenCalled()
  })

  it("puts the trigger on a reveal wrapper only when asked", () => {
    const { rerender } = render(<Row label="Bus" menu={menu()} />)
    const wrapper = () =>
      screen.getByRole("button", { name: "Actions for Bus" }).closest("[data-slot=row-menu]")
    expect(wrapper()).not.toHaveAttribute("data-reveal")
    rerender(<Row label="Bus" menu={menu(true)} />)
    expect(wrapper()).toHaveAttribute("data-reveal")
  })
})

describe("Row view value", () => {
  const menu = { label: "Actions for Bus", reveal: true, content: <DropdownMenuItem /> }

  it("keeps the value of a medium row in the regular weight", () => {
    render(<Row label="Bus" variant="view" open trailing="6m" />)
    expect(screen.getByText("6m").closest("[data-slot=item-actions]")).toHaveClass("font-normal")
  })

  it("lays a revealed menu over the value and keeps it in the tab order", async () => {
    render(<Row label="Bus" variant="view" trailing="6m" menu={menu} />)
    const trigger = screen.getByRole("button", { name: "Actions for Bus" })
    expect(trigger.closest("[data-slot=row-menu]")).toHaveClass("absolute")
    expect(screen.getByText("6m")).toHaveAttribute("data-slot", "row-value")
    await userEvent.tab()
    await userEvent.tab()
    expect(trigger).toHaveFocus()
  })
})

describe("Row menu reveal", () => {
  // jsdom applies no CSS: the classes are the only trace of when the trigger shows.
  it("shows a focused trigger only for keyboard focus, so it never covers the value", () => {
    const menu = { label: "Actions for Bus", reveal: true, content: <DropdownMenuItem /> }
    render(<Row label="Bus" variant="view" trailing="6m" menu={menu} />)
    const wrapper = screen
      .getByRole("button", { name: "Actions for Bus" })
      .closest("[data-slot=row-menu]")
    expect(wrapper).toHaveClass("has-[button:focus-visible]:opacity-100")
    expect(wrapper).not.toHaveClass("focus-within:opacity-100")
  })
})

describe("ErrorState", () => {
  it("shows the message of a thrown Error", () => {
    render(<ErrorState error={new Error("backend is down")} />)
    expect(screen.getByText(/backend is down/)).toBeInTheDocument()
  })

  it("does not read as an empty list", () => {
    render(<ErrorState error={new Error("boom")} />)
    expect(screen.getByRole("alert")).toHaveTextContent("boom")
  })

  it("stringifies a thrown non-Error", () => {
    render(<ErrorState error="just a string" />)
    expect(screen.getByText(/just a string/)).toBeInTheDocument()
  })
})

describe("EmptyList", () => {
  it("renders the empty message", () => {
    render(<EmptyList>No networks yet.</EmptyList>)
    expect(screen.getByText("No networks yet.")).toBeInTheDocument()
  })
})
