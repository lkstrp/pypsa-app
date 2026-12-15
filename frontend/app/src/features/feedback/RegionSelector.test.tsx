/** The region selector: a drag in any direction resolves a rect, Esc resolves null, a tiny drag is ignored. */
import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { RegionSelector } from "./RegionSelector"

function drag(overlay: HTMLElement, from: [number, number], to: [number, number]) {
  fireEvent.pointerDown(overlay, { clientX: from[0], clientY: from[1], pointerId: 1 })
  fireEvent.pointerMove(overlay, { clientX: to[0], clientY: to[1], pointerId: 1 })
  fireEvent.pointerUp(overlay, { clientX: to[0], clientY: to[1], pointerId: 1 })
}

describe("RegionSelector", () => {
  beforeEach(() => {
    HTMLElement.prototype.setPointerCapture = vi.fn()
    HTMLElement.prototype.releasePointerCapture = vi.fn()
  })

  it("resolves the normalised rect of a drag in any direction", () => {
    const onDone = vi.fn()
    render(<RegionSelector onDone={onDone} />)
    drag(screen.getByTestId("region-selector"), [100, 50], [40, 10])
    expect(onDone).toHaveBeenCalledWith({ x: 40, y: 10, width: 60, height: 40 })
  })

  it("resolves null on Esc", () => {
    const onDone = vi.fn()
    render(<RegionSelector onDone={onDone} />)
    fireEvent.keyDown(window, { key: "Escape" })
    expect(onDone).toHaveBeenCalledWith(null)
  })

  it("ignores a click and a 5 px drag and keeps the overlay", () => {
    const onDone = vi.fn()
    render(<RegionSelector onDone={onDone} />)
    const overlay = screen.getByTestId("region-selector")
    drag(overlay, [10, 10], [10, 10])
    drag(overlay, [10, 10], [15, 80])
    expect(onDone).not.toHaveBeenCalled()
    expect(screen.getByTestId("region-selector")).toBeInTheDocument()
  })

  it("carries data-capture-exclude", () => {
    render(<RegionSelector onDone={vi.fn()} />)
    expect(screen.getByTestId("region-selector")).toHaveAttribute("data-capture-exclude")
  })
})
