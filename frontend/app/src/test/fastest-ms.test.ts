import { afterEach, describe, expect, it, vi } from "vitest"
import { expectLinearCost } from "./fastest-ms"

const SIZE = 200_000
const BOUND_MS = 1000

/** A `run` that takes `cost(size)` ms on a fake clock, times the slowdown of the nth run. */
function clockedRun(
  cost: (size: number) => number,
  slowdown: (runIndex: number) => number = () => 1,
) {
  let now = 0
  let runIndex = 0
  vi.spyOn(performance, "now").mockImplementation(() => now)
  return (size: number) => () => {
    now += cost(size) * slowdown(runIndex++)
  }
}

describe("expectLinearCost", () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("accepts linear work when the machine was busy only while timing the whole input", () => {
    const run = clockedRun(
      (size) => (1200 * size) / SIZE,
      (runIndex) => (runIndex < 3 ? 2.02 : 1),
    )
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).not.toThrow()
  })

  it("accepts linear work on a machine that stays slow", () => {
    const run = clockedRun((size) => (3600 * size) / SIZE)
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).not.toThrow()
  })

  it("rejects quadratic work", () => {
    const run = clockedRun((size) => 4000 * (size / SIZE) ** 2)
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).toThrow(/a quarter took 250 ms/)
  })

  it("rejects quadratic work when the machine was busy only while timing the whole input", () => {
    const run = clockedRun(
      (size) => 4000 * (size / SIZE) ** 2,
      (runIndex) => (runIndex < 3 ? 3 : 1),
    )
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).toThrow(/a quarter took 250 ms/)
  })

  it("rejects linear work too slow for the bound at a quarter of the input", () => {
    const run = clockedRun((size) => (12_000 * size) / SIZE)
    expect(() => expectLinearCost(run, SIZE, BOUND_MS)).toThrow(/a quarter of the input/)
  })
})
