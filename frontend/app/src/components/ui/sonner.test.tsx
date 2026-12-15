import { render } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { Toaster } from "./sonner"

describe("Toaster", () => {
  // Sonner drops unknown props, so the marker has to sit on an element of our own.
  it("wraps the toaster in a capture-excluded element", () => {
    const { container } = render(<Toaster />)
    expect(container.firstElementChild).toHaveAttribute("data-capture-exclude")
  })
})
