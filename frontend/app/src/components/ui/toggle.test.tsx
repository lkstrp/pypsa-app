/** Toggle and ToggleGroupItem forward `shape` to their variants, so `shape="pill"` rounds fully. */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { Toggle } from "./toggle"
import { ToggleGroup, ToggleGroupItem } from "./toggle-group"

describe("Toggle", () => {
  it("applies the pill shape", () => {
    render(<Toggle shape="pill" aria-label="x" />)
    expect(screen.getByLabelText("x")).toHaveClass("rounded-full")
  })

  it("applies the pill shape inside a group", () => {
    render(
      <ToggleGroup aria-label="g">
        <ToggleGroupItem value="a" shape="pill" aria-label="a" />
      </ToggleGroup>,
    )
    expect(screen.getByLabelText("a")).toHaveClass("rounded-full")
  })
})
