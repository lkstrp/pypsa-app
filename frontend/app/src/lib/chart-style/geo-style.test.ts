import { describe, expect, it } from "vitest"
import {
  categoryColors,
  geoScale,
  pieBbox,
  pieRadius,
  PIE_MAX_RADIUS_PX,
  PIE_MIN_RADIUS_PX,
} from "./geo-style"

describe("geoScale", () => {
  it("makes a diverging range symmetric", () => {
    const scale = geoScale({ values: [-2, 8], unit: "MW" })
    expect(scale.low).toBe(-8)
    expect(scale.high).toBe(8)
    expect(scale.kind).toBe("ramp")
  })

  it("gives null outside a set range", () => {
    const scale = geoScale({ values: [0, 100], unit: "MW", range: [0, 10] })
    expect(scale.colorOf(5)).not.toBeNull()
    expect(scale.colorOf(11)).toBeNull()
    expect(scale.colorOf(-1)).toBeNull()
  })

  it("keeps values beyond the band edges on the end colours", () => {
    const scale = geoScale({ values: [0, 10], unit: null, bands: [0, 5, 10] })
    expect(scale.kind).toBe("bands")
    expect(scale.colorOf(-100)).toBe(scale.colors[0])
    expect(scale.colorOf(100)).toBe(scale.colors[scale.colors.length - 1])
  })
})

describe("pieBbox", () => {
  it("pads a single bus by at least 1.5 degrees of longitude and 1 of latitude", () => {
    const [west, south, east, north] = pieBbox([{ bus: "a", lon: 10, lat: 50, slices: [] }])
    expect(10 - west).toBeGreaterThanOrEqual(1.5)
    expect(east - 10).toBeGreaterThanOrEqual(1.5)
    expect(50 - south).toBeGreaterThanOrEqual(1)
    expect(north - 50).toBeGreaterThanOrEqual(1)
  })
})

describe("pieRadius", () => {
  it("is floored and capped", () => {
    expect(pieRadius(0, 10)).toBe(PIE_MIN_RADIUS_PX)
    expect(pieRadius(10, 10)).toBe(PIE_MAX_RADIUS_PX)
  })
})

describe("geoScale.colorOf", () => {
  it("matches the continuous ends and clamps", () => {
    const scale = geoScale({ values: [0, 10], unit: null })
    expect(scale.colorOf(-5)).toBe(scale.colorOf(0))
    expect(scale.colorOf(99)).toBe(scale.colorOf(10))
    expect(scale.colorOf(0)).not.toBe(scale.colorOf(10))
    expect(scale.legend).toMatchObject({ kind: "ramp", low: 0, high: 10 })
    expect(geoScale({ values: [3], unit: null }).colorOf(3)).toMatch(/^#/)
  })
  it("gives no colour outside a set range", () => {
    const scale = geoScale({ values: [0, 10], unit: null, range: [2, 8] })
    expect(scale.colorOf(1)).toBeNull()
    expect(scale.colorOf(9)).toBeNull()
    expect(scale.colorOf(2)).toMatch(/^#/)
    expect(scale.colorOf(8)).toMatch(/^#/)
  })
  it("picks the band holding the value", () => {
    const scale = geoScale({ values: [0, 10], unit: null, bands: [0, 5, 10] })
    if (scale.legend!.kind !== "bands") throw new Error("expected bands")
    const [below, first, second, above] = scale.legend!.pieces.map((p) => p.color)
    expect(scale.colorOf(-1)).toBe(below)
    expect(scale.colorOf(2)).toBe(first)
    expect(scale.colorOf(5)).toBe(first)
    expect(scale.colorOf(5.1)).toBe(second)
    expect(scale.colorOf(11)).toBe(above)
  })
})

describe("categoryColors", () => {
  const theme = { categorical: ["#aaaaaa", "#bbbbbb", "#cccccc"] }

  it("keeps a class's own colour, else takes the palette by class index", () => {
    expect(categoryColors([{ color: "#111111" }, { color: null }, {}], theme)).toEqual([
      "#111111",
      "#bbbbbb",
      "#cccccc",
    ])
  })

  it("wraps past the end of the palette", () => {
    const colors = categoryColors(
      Array.from({ length: 4 }, () => ({ color: null })),
      theme,
    )
    expect(colors[3]).toBe("#aaaaaa")
  })
})
