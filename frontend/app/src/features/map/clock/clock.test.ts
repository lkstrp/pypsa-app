import { describe, expect, it } from "vitest"
import type { Axis } from "./axis"
import { clockOf, formatClock, layerTime, mergeAxes, parseClock, selectionOf } from "./clock"

const H = 3_600_000
const T0 = Date.UTC(2013, 0, 1)

/** A datetime axis with hourly-spaced snapshots at `offsetH + 2k` hours, k < count. */
function axisAt(offsetH: number, count: number, extra: Partial<Axis> = {}): Axis {
  const snapshots = Array.from({ length: count }, (_, k) => T0 + (offsetH + 2 * k) * H)
  return {
    datetime: true,
    snapshots,
    start: snapshots[0]!,
    end: snapshots[count - 1]! + 2 * H,
    buckets: { M: [], W: [], D: [] },
    offered: ["all", "snapshot"],
    ...extra,
  }
}

const rank: Axis = {
  datetime: false,
  snapshots: [0, 1, 2],
  start: 0,
  end: 3,
  buckets: { M: [], W: [], D: [] },
  offered: ["all", "snapshot"],
}

describe("clock value", () => {
  it("round-trips a datetime and an index clock", () => {
    const dt = { step: "snapshot", at: T0 + 4 * H } as const
    expect(formatClock(dt)).toBe("snapshot:2013-01-01T04:00:00.000Z")
    expect(parseClock(formatClock(dt))).toEqual(dt)
    const idx = { step: "snapshot", at: 7 } as const
    expect(formatClock(idx)).toBe("snapshot:7")
    expect(parseClock("snapshot:7")).toEqual(idx)
    expect(parseClock(formatClock({ step: "all", at: null }))).toEqual({ step: "all", at: null })
  })

  it("falls back to all for an old t link or garbage", () => {
    const all = { step: "all", at: null }
    expect(parseClock("D/2013-01-01T00:00:00.000Z")).toEqual(all)
    expect(parseClock("")).toEqual(all)
    expect(parseClock("D:nonsense")).toEqual(all)
    expect(parseClock("hour:5")).toEqual(all)
  })

  it("falls back to all for a value outside the Date range or overflowing to Infinity", () => {
    const all = { step: "all", at: null }
    expect(parseClock("snapshot:8640000000000001")).toEqual(all)
    expect(parseClock(`D:${"9".repeat(400)}`)).toEqual(all)
  })
})

describe("mergeAxes", () => {
  it("returns null for no axes", () => {
    expect(mergeAxes([])).toBeNull()
  })

  it("unions and sorts snapshots, and drops a hidden layer the caller left out", () => {
    const a = axisAt(0, 3) // 0, 2, 4
    const b = axisAt(1, 3) // 1, 3, 5
    const both = mergeAxes([b, a])!
    expect(both.snapshots).toEqual([0, 1, 2, 3, 4, 5].map((h) => T0 + h * H))
    expect(mergeAxes([a])!.snapshots).toEqual([0, 2, 4].map((h) => T0 + h * H))
  })

  it("de-duplicates shared bucket starts", () => {
    const day = (d: number) => T0 + d * 24 * H
    const a = axisAt(0, 3, { buckets: { M: [], W: [], D: [day(0), day(1)] } })
    const b = axisAt(1, 3, { buckets: { M: [], W: [], D: [day(1), day(2)] } })
    expect(mergeAxes([a, b])!.buckets.D).toEqual([day(0), day(1), day(2)])
  })
})

describe("layerTime", () => {
  const a = axisAt(0, 3) // snapshots at 0, 2, 4 h
  const b = axisAt(1, 3) // 1, 3, 5 h
  const merged = mergeAxes([a, b])!

  it("gives every layer its own whole window on all", () => {
    const t = layerTime(a, { step: "all", at: null }, merged)
    expect(t.request).toEqual({ step: "all", window: null })
    expect(t.shown).toBe(a.start)
    expect(t.exact).toBe(true)
  })

  it("resolves a snapshot time to each layer's own snapshot", () => {
    const clock = { step: "snapshot", at: T0 + 2 * H } as const
    const ta = layerTime(a, clock, merged)
    expect(ta.shown).toBe(T0 + 2 * H)
    expect(ta.exact).toBe(true)
    const tb = layerTime(b, clock, merged)
    expect(tb.shown).toBe(T0 + 1 * H) // nearest, tie goes to the earlier one
    expect(tb.exact).toBe(false)
  })

  it("reports the nearest snapshot with exact false for a time out of range", () => {
    const t = layerTime(a, { step: "snapshot", at: T0 + 5 * H }, merged)
    expect(t.shown).toBe(T0 + 4 * H)
    expect(t.exact).toBe(false)
    expect(t.label).toContain("04:00")
  })

  it("maps a calendar bucket start to the layer's containing bucket", () => {
    const day = (d: number) => T0 + d * 24 * H
    const dl = axisAt(0, 3, {
      end: day(3),
      buckets: { M: [], W: [], D: [day(0), day(1), day(2)] },
      offered: ["all", "D", "snapshot"],
    })
    const m = mergeAxes([dl])!
    const t = layerTime(dl, { step: "D", at: day(1) }, m)
    expect(t.shown).toBe(day(1))
    expect(t.exact).toBe(true)
    expect(t.request.step).toBe("D")
    const late = layerTime(dl, { step: "D", at: day(5) }, m)
    expect(late.shown).toBe(day(2))
    expect(late.exact).toBe(false)
  })

  it("keeps a time inside a calendar bucket on that bucket, even past its midpoint", () => {
    const day = (d: number) => T0 + d * 24 * H
    const dl = axisAt(0, 3, {
      end: day(3),
      buckets: { M: [], W: [], D: [day(0), day(1), day(2)] },
      offered: ["all", "D", "snapshot"],
    })
    const m = mergeAxes([dl])!
    const t = layerTime(dl, { step: "D", at: day(1) + 15 * H }, m)
    expect(t.shown).toBe(day(1))
    expect(t.exact).toBe(true)
    expect(selectionOf({ step: "D", at: day(1) + 15 * H }, m)).toEqual({ step: "D", index: 1 })
  })

  it("falls back to the nearest calendar bucket when none contains the time", () => {
    const day = (d: number) => T0 + d * 24 * H
    const hours = (d: number) => Array.from({ length: 24 }, (_, h) => day(d) + h * H)
    const a: Axis = {
      datetime: true,
      snapshots: [...hours(0), ...hours(3)],
      start: day(0),
      end: day(4),
      buckets: { M: [T0], W: [], D: [day(0), day(3)] },
      offered: ["all", "D", "snapshot"],
    }
    const b: Axis = {
      datetime: true,
      snapshots: hours(2),
      start: day(2),
      end: day(3),
      buckets: { M: [T0], W: [], D: [day(2)] },
      offered: ["all", "D", "snapshot"],
    }
    const t = layerTime(a, { step: "D", at: day(2) }, mergeAxes([a, b])!)
    expect(t.shown).toBe(day(3))
    expect(t.exact).toBe(false)
  })

  it("draws a non-datetime layer's whole window on a datetime clock", () => {
    const t = layerTime(rank, { step: "snapshot", at: T0 }, merged)
    expect(t.request).toEqual({ step: "all", window: null })
    expect(t.label).toBe("showing all snapshots")
  })
})

describe("the strip's selection and the clock", () => {
  const axis = axisAt(0, 4) // snapshots at hours 0, 2, 4, 6

  it("maps a clock to the merged bucket holding it and back", () => {
    const clock = { step: "snapshot", at: T0 + 4 * H } as const
    expect(selectionOf(clock, axis)).toEqual({ step: "snapshot", index: 2 })
    expect(clockOf({ step: "snapshot", index: 2 }, axis)).toEqual(clock)
  })

  it("snaps a clock between snapshots to the nearest one", () => {
    expect(selectionOf({ step: "snapshot", at: T0 + 5 * H + 1 }, axis)).toEqual({
      step: "snapshot",
      index: 3,
    })
  })

  it("maps the whole horizon to the first slot and back to all", () => {
    expect(selectionOf({ step: "all", at: null }, axis)).toEqual({ step: "all", index: 0 })
    expect(clockOf({ step: "all", index: 0 }, axis)).toEqual({ step: "all", at: null })
  })

  it("falls back to all for a step the axis has no buckets for or an index past the end", () => {
    expect(selectionOf({ step: "D", at: T0 }, axis)).toEqual({ step: "all", index: 0 })
    expect(clockOf({ step: "snapshot", index: 9 }, axis)).toEqual({ step: "all", at: null })
  })
})
