import { render } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { Toolbar } from "./Toolbar"

describe("Toolbar", () => {
  it("is at least as tall as SectionBar (h-8), so side-by-side rules line up", () => {
    // jsdom has no layout, so the floor is asserted as its class.
    const { container } = render(<Toolbar>x</Toolbar>)
    const bar = container.querySelector(".min-h-8")
    expect(bar).not.toBeNull()
    // py-1 + 24px controls = 32px.
    expect(bar!.classList.contains("py-1")).toBe(true)
    expect(bar!.classList.contains("py-1.5")).toBe(false)
  })
})
