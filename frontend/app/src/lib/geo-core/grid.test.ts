import { describe, expect, it } from "vitest"
import type { GridPayload } from "@/lib/chart-style"
import { encodeGrid } from "./grid"

const theme = { categorical: ["#111111", "#222222"] }

const LINT: GridPayload["lint"] = {
  facet: null,
  notes: [],
  panels: 1,
  points: 0,
  series: null,
  series_count: 0,
  unit: null,
  x: null,
}

function payload(data: Partial<GridPayload["data"]> = {}, unit: string | null = "K"): GridPayload {
  return {
    definition: { source: "grid", files: ["f"], form: "cells", query: {} },
    unit,
    lint: LINT,
    networks: [],
    data: {
      kind: "grid",
      name: "t",
      bbox: [6, 47, 8, 49],
      x: [6.5, 7.5],
      y: [47.5, 48.5],
      values: [
        [1, null],
        [3, Number.NaN],
      ],
      factor: 1,
      ...data,
    },
  }
}

describe("encodeGrid", () => {
  it("lists the finite cells by coordinate and feeds their values to the scale", () => {
    const enc = encodeGrid(payload(), { query: { bands: 3 }, colormap: "magma", theme })
    expect(enc.cells).toEqual([
      [6.5, 47.5, 1],
      [6.5, 48.5, 3],
    ])
    expect(enc.scale).toEqual({
      values: [1, 3],
      unit: "K",
      bands: 3,
      range: undefined,
      colormap: "magma",
    })
    expect(enc.classes).toBeNull()
  })

  it("edges the cells by half a step each side, whatever the direction of y", () => {
    const up = encodeGrid(payload(), { query: {}, colormap: null, theme })
    expect(up.edges).toEqual({ west: 6, east: 8, south: 47, north: 49 })
    expect([up.dx, up.dy]).toEqual([1, 1])
    expect(up.halfX).toBe(0.5)
    const down = encodeGrid(payload({ y: [48.5, 47.5] }), { query: {}, colormap: null, theme })
    expect(down.edges).toEqual(up.edges)
    expect(down.dy).toBe(-1)
    expect(down.halfY).toBe(0.5)
  })

  it("takes the bbox span as the step of a lone coordinate", () => {
    const enc = encodeGrid(payload({ x: [7], values: [[1], [2]] }), {
      query: {},
      colormap: null,
      theme,
    })
    expect(enc.dx).toBe(2)
    expect(enc.edges.west).toBe(6)
  })

  it("replaces the scale with the classes, coloured by their own colour or the palette by index", () => {
    const categories = [
      { label: "A", color: "#abcdef" },
      { label: "B", color: null },
      { label: "C", color: null },
    ]
    const enc = encodeGrid(payload({ categories }), { query: {}, colormap: null, theme })
    expect(enc.scale).toBeNull()
    expect(enc.classes).toEqual([
      { label: "A", color: "#abcdef" },
      { label: "B", color: "#222222" },
      { label: "C", color: "#111111" },
    ])
  })
})
