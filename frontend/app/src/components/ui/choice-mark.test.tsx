import { render } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ChoiceMark } from "./choice-mark"

describe("ChoiceMark", () => {
  it("shows the check only when checked", () => {
    const off = render(<ChoiceMark checked={false} />)
    expect(off.container.querySelector("svg")).toBeNull()
    const on = render(<ChoiceMark checked />)
    expect(on.container.querySelector("svg")).not.toBeNull()
  })

  it("is hidden from assistive technology", () => {
    const { container } = render(<ChoiceMark checked multiple />)
    expect(container.firstElementChild).toHaveAttribute("aria-hidden", "true")
  })
})
