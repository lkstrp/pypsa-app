/** Toggle and ToggleGroupItem forward `shape` to their variants, so `shape="pill"` rounds fully. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { Toggle } from "./toggle"
import { ToggleGroup, ToggleGroupItem } from "./toggle-group"

describe("Toggle", () => {
  it("applies the pill shape", () => {
    render(<Toggle shape="pill" aria-label="x" />)
    expect(screen.getByLabelText("x")).toHaveClass("rounded-full!")
  })

  it("applies the pill shape inside a group", () => {
    render(
      <ToggleGroup aria-label="g">
        <ToggleGroupItem value="a" shape="pill" aria-label="a" />
      </ToggleGroup>,
    )
    expect(screen.getByLabelText("a")).toHaveClass("rounded-full!")
  })
})

describe("ToggleGroup segmented", () => {
  it("keeps one pressed item that follows the click", async () => {
    const user = userEvent.setup()
    render(
      <ToggleGroup aria-label="role" variant="segmented" defaultValue={["a"]}>
        <ToggleGroupItem value="a">A</ToggleGroupItem>
        <ToggleGroupItem value="b">B</ToggleGroupItem>
      </ToggleGroup>,
    )
    expect(screen.getByRole("button", { name: "A" })).toHaveAttribute("aria-pressed", "true")
    await user.click(screen.getByRole("button", { name: "B" }))
    expect(screen.getByRole("button", { name: "B" })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: "A" })).toHaveAttribute("aria-pressed", "false")
  })

  it("rounds the item 8px inside the 10px track with 2px padding", () => {
    render(
      <ToggleGroup aria-label="role" variant="segmented">
        <ToggleGroupItem value="a">A</ToggleGroupItem>
      </ToggleGroup>,
    )
    expect(screen.getByRole("button", { name: "A" })).toHaveClass(
      "data-[variant=segmented]:rounded-md",
    )
  })

  it("turns a chip toggle on", async () => {
    const user = userEvent.setup()
    render(
      <Toggle variant="chip" shape="pill" aria-label="chip">
        chip
      </Toggle>,
    )
    await user.click(screen.getByLabelText("chip"))
    expect(screen.getByLabelText("chip")).toHaveAttribute("aria-pressed", "true")
  })
})
