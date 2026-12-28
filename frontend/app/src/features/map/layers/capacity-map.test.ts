import { describe, expect, expectTypeOf, it } from "vitest"
import type { z } from "zod"
import type { MapPayload } from "@/lib/geo-core"
import { parseColor } from "@/lib/registry/colour"
import {
  PIE_MAX_RADIUS_PX,
  chartPalette,
  formatLonLat,
  pieBbox,
  type GeoPayload,
} from "@/lib/chart-style"
import type { Schemas } from "@/lib/api/types"
import { capacityMapQuery, capacityMapType } from "./capacity-map"
import { payloadOf, payloadOfKind } from "@/test/fixtures/charts/map-payloads"

const paletteFor = (payload: MapPayload) => chartPalette(payload, false)
const ctx = { isDark: false, time: null, selection: [], viewBounds: null, frames: [] }

describe("capacity map layer", () => {
  const payload = payloadOfKind("capacity_map.capacity_map", "geo")
  const palette = paletteFor(payload)
  const layer = capacityMapType.build(
    payload,
    capacityMapType.params.parse({ query: payload.definition.query }),
    ctx,
  )
  const totals = payload.data.pies.map((p) => p.slices.reduce((s, x) => s + x.value, 0))

  it("emits one point per pie with carrier-coloured wedges and nothing else", () => {
    const { points, rasters, shapes } = layer.scene
    expect(points).toHaveLength(payload.data.pies.length)
    expect(rasters).toEqual([])
    expect(shapes).toEqual([])
    points.forEach((point, i) => {
      const pie = payload.data.pies[i]!
      expect(point).toMatchObject({
        id: pie.bus,
        position: [pie.lon, pie.lat],
        alpha: 1,
        ring: false,
        fill: parseColor(palette.style.colors.surface),
      })
      expect(point.wedges).toEqual(
        pie.slices.map((s) => ({
          value: s.value,
          color: parseColor(palette.colorFor(s.carrier, "carrier")),
        })),
      )
    })
    expect(Math.max(...points.map((p) => p.radiusPx))).toBe(PIE_MAX_RADIUS_PX)
    expect(points[totals.indexOf(Math.max(...totals))]!.radiusPx).toBe(PIE_MAX_RADIUS_PX)
  })

  it("frames the buses and lists each carrier once", () => {
    const [west, south, east, north] = pieBbox(payload.data.pies)
    expect(layer.bounds).toEqual({ west, south, east, north })
    expect(layer.defaultOpacity).toBe(1)
    const carriers = [...new Set(payload.data.pies.flatMap((p) => p.slices.map((s) => s.carrier)))]
    expect(layer.legend!.unit).toBe(payload.unit === null ? undefined : payload.unit)
    expect(layer.legend!.scale).toEqual({
      kind: "categories",
      items: carriers.map((c) => ({
        color: palette.colorFor(c, "carrier"),
        label: palette.nameFor(c, "carrier"),
      })),
    })
  })

  it("colours 100,000 buses on 24 carriers within budget", () => {
    const colours = Array.from({ length: 24 }, (_, i) => `rgb(${i}, 20, 30`.padEnd(63) + ")")
    const pies = Array.from({ length: 100_000 }, (_, i) => ({
      bus: `b${i}`,
      lon: 10,
      lat: 50,
      slices: [{ carrier: `c${i % 24}`, value: 1 }],
    }))
    const large: GeoPayload = {
      ...payload,
      definition: {
        ...payload.definition,
        style: { colors: Object.fromEntries(colours.map((c, i) => [`c${i}`, c])) },
      },
      data: { ...payload.data, pies },
    }
    const start = performance.now()
    const built = capacityMapType.build(large, capacityMapType.params.parse({}), ctx)
    expect(performance.now() - start).toBeLessThan(1500)
    expect(built.scene.points).toHaveLength(pies.length)
    expect(built.scene.points.every((p, i) => p.wedges![0]!.color[0] === i % 24)).toBe(true)
  })

  it("lists every slice on hover and gives null for an unknown id", () => {
    const pie = payload.data.pies[0]!
    const hover = layer.hover({ kind: "point", id: pie.bus })
    if (hover?.kind !== "pie") throw new Error("expected a pie hover")
    expect(hover.name).toBe(pie.bus)
    expect(hover.where).toBe(formatLonLat(pie.lon, pie.lat))
    expect(hover.slices).toHaveLength(pie.slices.length)
    expect(hover.slices.map((s) => s.item.label)).toEqual(
      pie.slices.map((s) => palette.nameFor(s.carrier, "carrier")),
    )
    expect(layer.hover({ kind: "point", id: "no-such-bus" })).toBeNull()
  })
})

describe("capacity map layer type", () => {
  it("mirrors the backend query type both ways", () => {
    expectTypeOf<z.output<typeof capacityMapQuery>>().toExtend<Schemas["CapacityMapQuery"]>()
    expectTypeOf<Schemas["CapacityMapQuery"]>().toExtend<z.output<typeof capacityMapQuery>>()
  })

  it("defaults to the optimal capacity metric", () => {
    expect(capacityMapType.params.parse({})).toEqual({
      form: "capacity_map",
      query: { metric: "optimal_capacity" },
    })
  })

  it("accepts a valid query and refuses a bad metric or key", () => {
    expect(
      capacityMapType.params.safeParse({
        query: { metric: "installed_capacity", carrier: ["wind"] },
      }).success,
    ).toBe(true)
    expect(capacityMapType.params.safeParse({ query: { metric: "peak" } }).success).toBe(false)
    expect(capacityMapType.params.safeParse({ query: { nope: 1 } }).success).toBe(false)
  })

  it("refuses a payload of another kind", () => {
    // Deliberately the wrong kind: build must refuse it.
    const other = payloadOf("grid.cells") as GeoPayload
    expect(() => capacityMapType.build(other, capacityMapType.params.parse({}), ctx)).toThrow(
      /capacity map layer got a grid payload/,
    )
  })
})
