import { describe, expect, it } from "vitest"
import type { Feature, GeometryPayload } from "@/lib/chart-style"
import { POINT_MIN_RADIUS_PX, radiusFor } from "@/lib/chart-style"
import {
  TOTAL,
  categoriesOf,
  categoryKey,
  encodeGeometry,
  linesOf,
  pointSizing,
  pointsOf,
} from "./geometry"

const feature = (properties: Record<string, unknown>, geometry?: Feature["geometry"]): Feature => ({
  properties,
  geometry,
})

const LINT: GeometryPayload["lint"] = {
  facet: null,
  notes: [],
  panels: 1,
  points: 0,
  series: null,
  series_count: 0,
  unit: null,
  x: null,
}

function payload(
  features: Feature[],
  data: Partial<GeometryPayload["data"]> = {},
  unit: string | null = "MW",
): GeometryPayload {
  return {
    definition: { source: "geometry", files: ["f"], form: "points", query: {} },
    unit,
    lint: LINT,
    networks: [],
    data: {
      kind: "geometry",
      name: "g",
      geometry: "point",
      key: "k",
      bbox: [0, 0, 1, 1],
      features,
      value: "mw",
      ...data,
    },
  }
}

describe("encodeGeometry", () => {
  it("names every feature and keeps the value of each, null where it has none", () => {
    const enc = encodeGeometry(
      payload([feature({ name: "A", mw: 3 }), feature({ mw: "x" }), feature({ name: 7, mw: 1 })]),
      null,
    )
    expect(enc.names).toEqual(["A", "#1", "7"])
    expect(enc.features.map((f) => f.properties?.name)).toEqual(["A", "#1", "7"])
    expect(enc.values).toEqual([3, null, 1])
    expect(enc.unit).toBe("MW")
  })

  it("hides a dimensionless unit", () => {
    expect(encodeGeometry(payload([], {}, "1"), null).unit).toBeUndefined()
  })

  it("feeds the scale the present values and the query's bands and range, only with a value column", () => {
    const features = [feature({ mw: 3 }), feature({ mw: null }), feature({ mw: 1 })]
    const polygon = { geometry: "polygon" } as const
    expect(encodeGeometry(payload(features, polygon), { bands: 4, range: [0, 9] }).scale).toEqual({
      values: [3, 1],
      unit: "MW",
      bands: 4,
      range: [0, 9],
    })
    expect(encodeGeometry(payload(features, { ...polygon, value: null }), null).scale).toBeNull()
  })
})

describe("categories", () => {
  it("keys a feature by its category property, else the total", () => {
    expect(categoryKey(feature({ kind: "wind" }), "kind")).toBe("wind")
    expect(categoryKey(feature({}), "kind")).toBe("")
    expect(categoryKey(feature({ kind: "wind" }), null)).toBe(TOTAL)
  })

  it("lists categories in first-seen order, or the total alone", () => {
    const features = ["b", "a", "b", "c"].map((kind) => feature({ kind }))
    expect(categoriesOf(features, "kind")).toEqual(["b", "a", "c"])
    expect(categoriesOf(features, null)).toEqual([TOTAL])
  })
})

describe("coordinates", () => {
  it("takes one point per Point and one per part of a MultiPoint", () => {
    expect(pointsOf(feature({}, { type: "Point", coordinates: [1, 2] }))).toEqual([[1, 2]])
    expect(
      pointsOf(feature({}, { type: "MultiPoint", coordinates: [[1, 2], "x", [3, 4]] })),
    ).toEqual([
      [1, 2],
      [3, 4],
    ])
    expect(pointsOf(feature({}))).toEqual([])
    expect(pointsOf(feature({}, { type: "Point", coordinates: "x" }))).toEqual([])
  })

  it("takes one polyline per LineString and one per part of a MultiLineString", () => {
    const line = [
      [0, 0],
      [1, 1],
    ]
    expect(linesOf(feature({}, { type: "LineString", coordinates: line }))).toEqual([line])
    expect(linesOf(feature({}, { type: "MultiLineString", coordinates: [line, line] }))).toEqual([
      line,
      line,
    ])
    expect(linesOf(feature({}))).toEqual([])
  })
})

describe("pointSizing", () => {
  it("sizes area-true against the largest, with the floor, up to the given maximum", () => {
    const sizing = pointSizing([100, 25, 1, -100], {
      hasValue: true,
      maxRadiusPx: 20,
      fallbackRadiusPx: 4,
    })
    expect(sizing.radiusOf(100)).toBe(20)
    expect(sizing.radiusOf(25)).toBe(Math.max(POINT_MIN_RADIUS_PX, radiusFor(25, 100, 20)))
    expect(sizing.radiusOf(1)).toBe(POINT_MIN_RADIUS_PX)
    expect(sizing.radiusOf(-100)).toBe(20)
    expect(sizing.radiusOf(null)).toBe(POINT_MIN_RADIUS_PX)
    expect(sizing.maxRadiusPx).toBe(20)
  })

  it("falls back to a fixed radius without a value column or without any size", () => {
    for (const sizing of [
      pointSizing([5, 9], { hasValue: false, maxRadiusPx: 20, fallbackRadiusPx: 4 }),
      pointSizing([0, 0], { hasValue: true, maxRadiusPx: 20, fallbackRadiusPx: 4 }),
    ]) {
      expect(sizing.radiusOf(9)).toBe(4)
      expect(sizing.maxRadiusPx).toBe(4)
    }
  })
})
