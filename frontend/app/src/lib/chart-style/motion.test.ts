import { describe, expect, it } from "vitest"

import { easeOut, MOTION } from "./motion"

describe("easeOut", () => {
  it("runs from 0 to 1", () => {
    expect(easeOut(0)).toBe(0)
    expect(easeOut(1)).toBe(1)
    expect(easeOut(0.5)).toBeCloseTo(0.875, 10)
  })

  it("decelerates: each step covers less than the one before", () => {
    const ts = [0, 0.25, 0.5, 0.75, 1]
    const steps = ts.slice(1).map((t, i) => easeOut(t) - easeOut(ts[i]))
    expect(steps.every((s, i) => s > 0 && (i === 0 || s < steps[i - 1]))).toBe(true)
  })
})

describe("MOTION", () => {
  it("is frozen and uses the shared easing", () => {
    expect(Object.isFrozen(MOTION)).toBe(true)
    expect(MOTION.update.durationMs).toBe(700)
    expect(MOTION.update.easing).toBe(easeOut)
  })
})
