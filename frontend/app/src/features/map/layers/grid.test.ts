import { describe, expect, expectTypeOf, it } from "vitest"
import type { z } from "zod"
import type { MapPayload } from "@/lib/geo-core"
import { chartPalette, geoScale, type GridPayload } from "@/lib/chart-style"
import { parseColor } from "@/lib/registry/colour"
import type { Schemas } from "@/lib/api/types"
import { gridType, gridQuery } from "./grid"
import { payloadOf, payloadOfKind } from "@/test/fixtures/charts/map-payloads"

const paletteFor = (payload: MapPayload) => chartPalette(payload, false)
const ctx = { isDark: false, time: null, selection: [], viewBounds: null, frames: [] }

function grid(edit?: (p: GridPayload) => GridPayload) {
  const base = payloadOfKind("grid.cells", "grid")
  const payload = edit ? edit(base) : base
  return { payload, layer: build(payload) }
}

function build(payload: GridPayload) {
  return gridType.build(payload, gridType.params.parse({ query: payload.definition.query }), ctx)
}

const pixel = (raster: { pixels: Uint8ClampedArray; width: number }, column: number, row: number) =>
  Array.from(
    raster.pixels.slice((row * raster.width + column) * 4, (row * raster.width + column) * 4 + 4),
  )

describe("grid layer", () => {
  it("bounds are the cell edges and row 0 is the northmost row", () => {
    const { payload, layer } = grid()
    expect(layer.bounds).toEqual({ west: 6, east: 12, south: 47, north: 53 })
    const [raster] = layer.scene.rasters
    expect(raster).toMatchObject({
      id: "grid",
      width: 6,
      height: 6,
      bounds: layer.bounds,
      alpha: 0.8,
    })
    const scale = geoScale({
      values: payload.data.values.flat().filter((v): v is number => v !== null),
      unit: payload.unit,
    })
    const topLeft = payload.data.values[5]![0]!
    expect(pixel(raster!, 0, 0)).toEqual([...parseColor(scale.colorOf(topLeft)!)!, 255])
    expect(layer.hover({ kind: "cell", id: "grid", column: 0, row: 0 })).toMatchObject({
      where: "6.50°E, 52.50°N",
    })
  })

  it("paints with the colormap the style names", () => {
    const { payload } = grid()
    const query = payload.definition.query
    const pixels = (style?: Record<string, unknown>) =>
      gridType.build(payload, gridType.params.parse({ query, style }), ctx).scene.rasters[0]!.pixels
    expect(pixels({ colormap: "magma" })).not.toEqual(pixels())
  })

  it("refuses an unknown colormap and an inverted range", () => {
    expect(() => gridType.params.parse({ style: { colormap: "unknown" } })).toThrow()
    expect(() => gridType.params.parse({ query: { range: [10, 5] } })).toThrow()
    expect(gridType.params.parse({ query: { range: [5, 5] } }).query.range).toEqual([5, 5])
  })

  it("makes masked cells transparent", () => {
    const { layer } = grid((p) => ({
      ...p,
      data: {
        ...p.data,
        values: p.data.values.map((r, j) => (j === 5 ? r.map((v, i) => (i === 0 ? null : v)) : r)),
      },
    }))
    expect(pixel(layer.scene.rasters[0]!, 0, 0)).toEqual([0, 0, 0, 0])
    expect(layer.hover({ kind: "cell", id: "grid", column: 0, row: 0 })).toBeNull()
  })

  it("puts north up for descending y too", () => {
    const { layer } = grid()
    const flipped = grid((p) => ({
      ...p,
      data: { ...p.data, y: [...p.data.y].reverse(), values: [...p.data.values].reverse() },
    }))
    expect(flipped.layer.scene.rasters[0]!.pixels).toEqual(layer.scene.rasters[0]!.pixels)
  })

  it("hints the cell size and coarsening", () => {
    expect(grid().layer.legend!.hint).toBe("1° cells")
    const coarse = grid((p) => ({ ...p, data: { ...p.data, factor: 4 } }))
    expect(coarse.layer.legend!.hint).toBe("1° cells, coarsened 4×")
  })

  it("hovers a cell with its place and value", () => {
    const { payload, layer } = grid()
    const hover = layer.hover({ kind: "cell", id: "grid", column: 2, row: 1 })
    expect(hover).toMatchObject({ kind: "cell", name: payload.data.name, where: "8.50°E, 51.50°N" })
    expect(hover && hover.kind === "cell" && hover.value).toEqual({
      number: expect.any(String),
      unit: expect.any(String),
    })
    expect(layer.hover({ kind: "shape", id: "0" })).toBeNull()
  })
})

describe("classed grid layer", () => {
  const classed = () => {
    const base = payloadOfKind("grid.cells.classes", "grid")
    return { payload: base, layer: build(base) }
  }

  it("paints each class colour, the palette for a missing one, and nothing for null", () => {
    const { payload, layer } = classed()
    const theme = paletteFor(payload).style.colors
    const raster = layer.scene.rasters[0]!
    // The fixture's y runs south to north, so its first row is the bottom pixel row,
    // which holds only the lone Forest cell; the row above it is the first full one.
    const bottom = raster.height - 2
    expect(pixel(raster, 0, bottom)).toEqual([0, 0, 0, 0])
    expect(pixel(raster, 1, bottom)).toEqual([...parseColor(theme.categorical[1]!)!, 255])
    expect(pixel(raster, 0, 0)).toEqual([...parseColor("#d62728")!, 255])
    expect(pixel(raster, 13, bottom)).toEqual([...parseColor("#2ca02c")!, 255])
  })

  it("shows a category legend of the classes", () => {
    const { payload, layer } = classed()
    const theme = paletteFor(payload).style.colors
    expect(layer.legend!.scale).toEqual({
      kind: "categories",
      items: [
        { color: "#d62728", label: "Urban" },
        { color: theme.categorical[1], label: "Cropland" },
        { color: "#2ca02c", label: "Forest" },
      ],
    })
  })

  it("names the class on hover instead of a number", () => {
    const { layer } = classed()
    const bottom = layer.scene.rasters[0]!.height - 2
    expect(layer.hover({ kind: "cell", id: "grid", column: 13, row: bottom })).toMatchObject({
      kind: "cell",
      value: null,
      category: { label: "Forest", color: "#2ca02c" },
    })
    expect(layer.hover({ kind: "cell", id: "grid", column: 0, row: bottom })).toBeNull()
  })
})

describe("grid layer type", () => {
  it("mirrors the backend query type both ways", () => {
    expectTypeOf<z.output<typeof gridQuery>>().toExtend<Schemas["GridQuery"]>()
    expectTypeOf<Schemas["GridQuery"]>().toExtend<z.output<typeof gridQuery>>()
  })

  it("defaults to cells with an empty query", () => {
    expect(gridType.params.parse({})).toEqual({ form: "cells", query: {} })
  })

  it("accepts a valid value and refuses an unknown key or a wrong form", () => {
    expect(gridType.params.safeParse({ query: { variable: "t", bands: [1, 2] } }).success).toBe(
      true,
    )
    expect(gridType.params.safeParse({ query: { nope: 1 } }).success).toBe(false)
    expect(gridType.params.safeParse({ form: "choropleth" }).success).toBe(false)
  })

  it("refuses a band the backend refuses: 0, negative or fractional", () => {
    for (const band of [0, -1, 1.5])
      expect(gridType.params.safeParse({ query: { band } }).success).toBe(false)
    expect(gridType.params.safeParse({ query: { band: 2 } }).success).toBe(true)
  })

  it("accepts 13 band edges and refuses 14", () => {
    const edges = (count: number) => ({
      query: { bands: Array.from({ length: count }, (_, i) => i) },
    })
    expect(gridType.params.safeParse(edges(13)).success).toBe(true)
    expect(gridType.params.safeParse(edges(14)).success).toBe(false)
  })

  it("refuses classes with a range or bands, as the backend does", () => {
    const classes = [{ codes: [1], label: "Forest" }]
    expect(gridType.params.safeParse({ query: { classes } }).success).toBe(true)
    expect(gridType.params.safeParse({ query: { classes, range: [1, 5] } }).success).toBe(false)
    expect(gridType.params.safeParse({ query: { classes, bands: 4 } }).success).toBe(false)
  })

  it("refuses a payload of another kind", () => {
    // Deliberately the wrong kind: build must refuse it.
    const other = payloadOf("geometry.choropleth") as GridPayload
    expect(() => gridType.build(other, gridType.params.parse({}), ctx)).toThrow(
      /grid layer got a geometry payload/,
    )
  })
})
