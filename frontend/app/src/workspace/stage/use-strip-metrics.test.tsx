import { act, fireEvent, render, screen } from "@testing-library/react"
import { useRef, useState } from "react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { CHIP_FALLBACK_WIDTH, naturalWidth, useStripMetrics } from "./use-strip-metrics"

const CHIP_WIDTH = 50

function Strip() {
  const ref = useRef<HTMLDivElement>(null)
  const [chip, setChip] = useState(false)
  const metrics = useStripMetrics(ref, "a")
  return (
    <>
      <div ref={ref}>
        <span data-pill="" />
        {chip && <span data-chip="" />}
      </div>
      <button onClick={() => setChip(true)}>overflow</button>
      <output>{metrics?.chipWidth}</output>
    </>
  )
}

beforeEach(() => {
  // jsdom lays nothing out; give the chip a width so a measurement is visible.
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return this.hasAttribute("data-chip") ? CHIP_WIDTH : 10
  })
})
afterEach(() => vi.restoreAllMocks())

it("measures the chip when it first appears, without a tab change or resize", async () => {
  render(<Strip />)
  expect(screen.getByRole("status")).toHaveTextContent(String(CHIP_FALLBACK_WIDTH))

  await act(async () => fireEvent.click(screen.getByRole("button")))

  expect(screen.getByRole("status")).toHaveTextContent(String(CHIP_WIDTH))
})

it("adds back what a shrunk pill's truncated label hides", () => {
  const pill = document.createElement("div")
  pill.innerHTML = '<span class="truncate"></span>'
  const label = pill.firstElementChild as HTMLElement
  vi.spyOn(label, "scrollWidth", "get").mockReturnValue(120)
  vi.spyOn(label, "clientWidth", "get").mockReturnValue(80)
  // offsetWidth is 10 for a pill under the stub above.
  expect(naturalWidth(pill)).toBe(50)
})

it("caps the natural width at the pill's max-width", () => {
  const pill = document.createElement("div")
  pill.style.maxWidth = "30px"
  pill.innerHTML = '<span class="truncate"></span>'
  const label = pill.firstElementChild as HTMLElement
  vi.spyOn(label, "scrollWidth", "get").mockReturnValue(120)
  vi.spyOn(label, "clientWidth", "get").mockReturnValue(80)
  expect(naturalWidth(pill)).toBe(30)
})
