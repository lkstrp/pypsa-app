import { render } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { useSlotWidth } from "./slot-size"

function Slot() {
  const [ref, width] = useSlotWidth()
  return <div ref={ref}>{width}</div>
}

describe("useSlotWidth", () => {
  afterEach(() => vi.restoreAllMocks())

  // A width over the slot's own makes facing labels overlap, and the chart then hides one.
  it.each([
    [800, 800],
    [821, 800],
    [831, 800],
    [832, 832],
  ])("compiles a %i px slot at %i px, never wider than the slot", (slot, compiled) => {
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(slot)
    const { container } = render(<Slot />)
    expect(container.textContent).toBe(String(compiled))
  })
})
