import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { expectLinearCost } from "./fastest-ms"

const SIZE = 200_000
const BOUND_MS = 1000

let now = 0

beforeEach(() => {
  now = 0
  vi.spyOn(performance, "now").mockImplementation(() => now)
})

afterEach(() => {
  vi.restoreAllMocks()
})

/** Work that takes `cost(quarters)` ms, `slowdown` times that during the first `slowRuns` runs. */
function measured(cost: (quarters: number) => number, slowdown = 1, slowRuns = 0) {
  let runs = 0
  return (size: number) => () => {
    now += cost(size / (SIZE / 4)) * (runs++ < slowRuns ? slowdown : 1)
  }
}

describe("expectLinearCost", () => {
  it("accepts linear work when the machine is busy during the first runs only", () => {
    // The timings of a CI failure: 2231 ms for the whole, 190 ms for a quarter.
    const run = measured((q) => 190 * q, 2231 / 760, 3)
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).not.toThrow()
  })

  it("accepts linear work on a machine that stays slow", () => {
    const run = measured((q) => 900 * q)
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).not.toThrow()
  })

  it.each([1, 3])("rejects quadratic work with the first runs slowed %i times", (slowdown) => {
    const run = measured((q) => 190 * q ** 2, slowdown, 3)
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).toThrow("the whole input")
  })

  it("rejects a quarter of the input over the bound", () => {
    const run = measured((q) => 1100 * q)
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).toThrow("a quarter of the input")
  })
})
