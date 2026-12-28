import { describe, expect, expectTypeOf, it } from "vitest"
import type { z } from "zod"
import type { MapPayload } from "@/lib/geo-core"
import {
  POINT_MIN_RADIUS_PX,
  chartPalette,
  chartStyle,
  geoScale,
  lineWidths,
  type GeometryPayload,
  radiusFor,
} from "@/lib/chart-style"
import { parseColor } from "@/lib/registry/colour"
import type { Schemas } from "@/lib/api/types"
import { geometryQuery, geometryType } from "./geometry"
import { payloadOf, payloadOfKind } from "@/test/fixtures/charts/map-payloads"

const paletteFor = (payload: MapPayload) => chartPalette(payload, false)
const ctx = { isDark: false, time: null, selection: [], viewBounds: null, frames: [] }

type GeometryData = GeometryPayload["data"]

function build(payload: GeometryPayload) {
  return geometryType.build(
    payload,
    geometryType.params.parse({ query: payload.definition.query }),
    ctx,
  )
}

function geometry(name: string, edit?: (d: GeometryData) => GeometryData) {
  const base = payloadOfKind(name, "geometry")
  const payload = edit ? { ...base, data: edit(base.data) } : base
  return { payload, layer: build(payload) }
}

describe("geometry layer", () => {
  it("colours a choropleth by the scale under a land border, outline-only without a value", () => {
    const { payload, layer } = geometry("geometry.choropleth")
    const theme = paletteFor(payload).style.colors
    const values = payload.data.features.map((f) => (f.properties as { mw: number }).mw)
    const scale = geoScale({ values, unit: payload.unit })
    layer.scene.shapes.forEach((shape, i) => {
      expect(shape.fill).toEqual(parseColor(scale.colorOf(values[i]!)!))
      expect(shape.stroke).toEqual(parseColor(theme.landBorder))
      expect(shape.widthPx).toBe(0.5)
    })
    expect(layer.defaultOpacity).toBe(0.75)
    expect(layer.legend!.scale?.kind).toBe("ramp")
    const bare = geometry("geometry.choropleth", (d) => ({ ...d, value: null }))
    expect(bare.layer.legend!.scale).toBeNull()
    expect(bare.layer.scene.shapes[0]).toMatchObject({
      fill: null,
      stroke: parseColor(theme.ink),
      widthPx: chartStyle(false).map.strokePx,
    })
  })

  it("sizes points area-true with a white stroke and category swatches", () => {
    const { payload, layer } = geometry("geometry.points")
    const palette = paletteFor(payload)
    const mw = payload.data.features.map((f) => (f.properties as { mw: number }).mw)
    const largest = Math.max(...mw)
    layer.scene.shapes.forEach((shape, i) => {
      expect(shape.radiusPx).toBe(Math.max(POINT_MIN_RADIUS_PX, radiusFor(mw[i]!, largest, 16)))
      expect(shape.stroke).toEqual([255, 255, 255])
      expect(shape.widthPx).toBe(1)
    })
    const kind = (payload.data.features[0]!.properties as { kind: string }).kind
    expect(layer.scene.shapes[0]!.fill).toEqual(parseColor(palette.colorFor(kind, "kind")))
    const scale = layer.legend!.scale
    expect(scale?.kind).toBe("categories")
    expect(scale && scale.kind === "categories" && scale.items[0]).toEqual({
      color: palette.colorFor(kind, "kind"),
      label: palette.nameFor(kind, "kind"),
    })
    expect(layer.defaultOpacity).toBe(1)
    expect(layer.bounds).toEqual({ west: 7, south: 48.2, east: 11.2, north: 52.2 })
  })

  it("colours 100,000 points in 24 categories within budget", () => {
    const base = payloadOfKind("geometry.points", "geometry")
    const colours = Array.from({ length: 24 }, (_, i) => `rgb(${i}, 20, 30`.padEnd(63) + ")")
    const features = Array.from({ length: 100_000 }, (_, i) => ({
      ...base.data.features[0]!,
      properties: { kind: `c${i % 24}`, mw: 1 },
    }))
    const payload: GeometryPayload = {
      ...base,
      definition: {
        ...base.definition,
        style: { colors: Object.fromEntries(colours.map((c, i) => [`c${i}`, c])) },
      },
      data: { ...base.data, features },
    }
    const start = performance.now()
    const layer = build(payload)
    expect(performance.now() - start).toBeLessThan(1500)
    expect(layer.scene.shapes).toHaveLength(features.length)
    expect(layer.scene.shapes.every((shape, i) => shape.fill![0] === i % 24)).toBe(true)
  })

  it("widths lines by value", () => {
    const { payload, layer } = geometry("geometry.lines")
    const caps = payload.data.features.map((f) => (f.properties as { capacity: number }).capacity)
    const width = lineWidths(caps)
    layer.scene.shapes.forEach((shape, i) => {
      expect(shape.widthPx).toBe(width(caps[i]!))
      expect(shape.fill).toBeNull()
    })
    expect(layer.legend).toMatchObject({ scale: null, hint: "width by value" })
  })

  it("hovers a feature by name, category and value", () => {
    const { payload, layer } = geometry("geometry.points")
    const palette = paletteFor(payload)
    const hover = layer.hover({ kind: "shape", id: "0" })
    expect(hover).toMatchObject({
      kind: "feature",
      name: "Alder",
      category: { color: palette.colorFor("wind", "kind"), label: palette.nameFor("wind", "kind") },
    })
    expect(hover && hover.kind === "feature" && hover.value).toMatchObject({
      number: expect.stringContaining("120"),
    })
    const bare = geometry("geometry.points", (d) => ({ ...d, value: null, category: null }))
    expect(bare.layer.hover({ kind: "shape", id: "0" })).toMatchObject({
      category: null,
      value: null,
    })
  })
})

describe("geometry layer type", () => {
  it("mirrors the backend query type both ways", () => {
    expectTypeOf<z.output<typeof geometryQuery>>().toExtend<Schemas["GeometryQuery"]>()
    expectTypeOf<Schemas["GeometryQuery"]>().toExtend<z.output<typeof geometryQuery>>()
  })

  it("defaults to a choropleth with an empty query", () => {
    expect(geometryType.params.parse({})).toEqual({ form: "choropleth", query: {} })
  })

  it("accepts each form and refuses an unknown form or key", () => {
    for (const form of ["choropleth", "points", "lines"])
      expect(geometryType.params.safeParse({ form }).success).toBe(true)
    expect(geometryType.params.safeParse({ form: "cells" }).success).toBe(false)
    expect(geometryType.params.safeParse({ query: { nope: 1 } }).success).toBe(false)
  })

  it("starts a fresh source on the first form that draws it", async () => {
    const tried: string[] = []
    const params = await geometryType.initialParams!(async (p) => {
      tried.push(p.form)
      return p.form === "points"
    })
    expect(tried).toEqual(["choropleth", "points"])
    expect(params).toEqual(geometryType.params.parse({ form: "points" }))
  })

  it("keeps the default form when no form draws the source", async () => {
    const params = await geometryType.initialParams!(async () => false)
    expect(params).toEqual(geometryType.params.parse({}))
  })

  it("accepts 13 band edges and refuses 14", () => {
    const edges = (count: number) => ({
      query: { bands: Array.from({ length: count }, (_, i) => i) },
    })
    expect(geometryType.params.safeParse(edges(13)).success).toBe(true)
    expect(geometryType.params.safeParse(edges(14)).success).toBe(false)
  })

  it("refuses a payload of another kind", () => {
    // Deliberately the wrong kind: build must refuse it.
    const other = payloadOf("grid.cells") as GeometryPayload
    expect(() => geometryType.build(other, geometryType.params.parse({}), ctx)).toThrow(
      /geometry layer got a grid payload/,
    )
  })
})
