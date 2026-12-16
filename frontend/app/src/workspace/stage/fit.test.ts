import { describe, expect, it } from "vitest"
import { fitCount } from "./fit"

describe("fitCount", () => {
  it("shows every pill when they fit without the chip", () => {
    expect(fitCount(300, [100, 100, 100], 60)).toBe(3)
  })

  it("reserves room for the chip once something overflows", () => {
    expect(fitCount(250, [100, 100, 100], 60)).toBe(1)
    expect(fitCount(260, [100, 100, 100], 60)).toBe(2)
  })

  it("counts the gap between every two visible items", () => {
    // Three pills and two gaps need 308; past that the chip takes its width and a gap per pill shown.
    expect(fitCount(308, [100, 100, 100], 60, 4)).toBe(3)
    expect(fitCount(307, [100, 100, 100], 60, 4)).toBe(2)
    expect(fitCount(267, [100, 100, 100], 60, 4)).toBe(1)
  })

  it("always keeps one pill", () => {
    expect(fitCount(10, [100, 100], 60)).toBe(1)
  })

  it("is zero for no pills", () => {
    expect(fitCount(100, [], 60)).toBe(0)
  })
})
