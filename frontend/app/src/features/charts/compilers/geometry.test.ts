import { describe, expect, it } from "vitest"
import { compileChart } from "./index"
import { INK } from "./theme"
import { compileOptions, fixture, one, seriesOf } from "./test-fixtures"

function compiled(name: string) {
  const payload = fixture(name)
  return { payload, ...compileChart(payload, compileOptions(payload, false)) }
}

describe("compileGeometry", () => {
  it("draws a choropleth as a map series under the registered key with a visual map", () => {
    const { payload, option, maps } = compiled("geometry.choropleth")
    if (payload.data.kind !== "geometry") throw new Error("not geometry")
    const [series] = seriesOf(option)
    if (series?.type !== "map") throw new Error("expected a map series")
    expect(series.map).toBe(payload.data.key)
    expect(maps?.map((m) => m.key)).toContain(payload.data.key)
    expect(one(option.visualMap, "visualMap").type).toBe("continuous")
    expect(series.data).toHaveLength(3)
    expect(one(option.geo, "geo").roam).toBe(false)
  })

  it("draws an outline-only map series without a value", () => {
    const payload = fixture("geometry.choropleth")
    if (payload.data.kind !== "geometry") throw new Error("not geometry")
    const bare = { ...payload, data: { ...payload.data, value: null } }
    const { option } = compileChart(bare, compileOptions(bare, false))
    const [series] = seriesOf(option)
    expect(series?.type).toBe("map")
    expect(option.visualMap).toBeUndefined()
  })

  it("draws points as scatter on geo, one series per category, area-true and capped", () => {
    const { payload, option } = compiled("geometry.points")
    if (payload.data.kind !== "geometry") throw new Error("not geometry")
    const peak = Math.max(
      ...payload.data.features.map((f) => Number((f.properties as { mw: number }).mw)),
    )
    const all = seriesOf(option)
    expect(all.length).toBeGreaterThan(1)
    for (const series of all) {
      if (series.type !== "scatter") throw new Error("expected scatter")
      expect(series.coordinateSystem).toBe("geo")
      const size = series.symbolSize as (value: number[]) => number
      expect(size([0, 0, peak])).toBe(56)
      expect(size([0, 0, peak / 4])).toBeCloseTo(28)
    }
    expect(option.legend).toBeDefined()
  })

  it("rims each point in ink, and above 300 points with a hairline in the card's ground", () => {
    const base = fixture("geometry.points")
    if (base.data.kind !== "geometry") throw new Error("not geometry")
    const source = base.data.features
    const rims = (count: number) => {
      const features = Array.from({ length: count }, (_, i) => source[i % source.length]!)
      const payload = { ...base, data: { ...base.data, features } } as typeof base
      const options = compileOptions(payload, false)
      const { option } = compileChart(payload, options)
      const styles = seriesOf(option).map((series) => {
        if (series.type !== "scatter") throw new Error("expected scatter")
        return series.itemStyle
      })
      return { styles, theme: options.palette.theme }
    }
    const few = rims(300)
    for (const style of few.styles) {
      expect(style).toMatchObject({ borderColor: few.theme.ink, borderWidth: INK.mark })
    }
    const many = rims(301)
    for (const style of many.styles) {
      expect(style).toMatchObject({ borderColor: many.theme.surface, borderWidth: 0.5 })
    }
  })

  it("compiles many points with unique categories in linear time", () => {
    const payload = fixture("geometry.points")
    if (payload.data.kind !== "geometry") throw new Error("not geometry")
    const base = payload.data.features[0].properties as object
    const N = 20000
    const features = Array.from({ length: N }, (_, i) => ({
      type: "Feature" as const,
      properties: { ...base, cat: `c${i}` },
      geometry: { type: "Point" as const, coordinates: [i % 180, (i % 80) - 40] },
    }))
    const big = { ...payload, data: { ...payload.data, category: "cat", features } }
    const start = performance.now()
    const { option } = compileChart(big, compileOptions(big, false))
    expect(performance.now() - start).toBeLessThan(1500)
    const series = seriesOf(option)
    expect(series).toHaveLength(N)
    expect(series[N - 1]?.name).toBe(`c${N - 1}`)
  })

  it("expands a MultiPoint into one point per part", () => {
    const payload = fixture("geometry.points")
    if (payload.data.kind !== "geometry") throw new Error("not geometry")
    const multi = {
      type: "Feature" as const,
      properties: { ...(payload.data.features[0].properties as object) },
      geometry: {
        type: "MultiPoint" as const,
        coordinates: [
          [1, 2],
          [3, 4],
          [5, 6],
        ],
      },
    }
    const count = (features: unknown[]) => {
      const next = { ...payload, data: { ...payload.data, features } } as typeof payload
      const { option } = compileChart(next, compileOptions(next, false))
      return seriesOf(option).reduce(
        (n, s) => n + ((s.data as unknown[] | undefined)?.length ?? 0),
        0,
      )
    }
    expect(count([multi])).toBe(3)
  })

  it("draws lines as polylines 1 to 6 px wide by value", () => {
    const { option } = compiled("geometry.lines")
    const [series] = seriesOf(option)
    if (series?.type !== "lines") throw new Error("expected lines")
    expect(series.polyline).toBe(true)
    const widths = (series.data as { lineStyle: { width: number } }[]).map((d) => d.lineStyle.width)
    expect(Math.min(...widths)).toBe(1)
    expect(Math.max(...widths)).toBe(6)
  })

  it("pads the geo box by the largest symbol radius for points and half the widest line", () => {
    const edge = (name: string) => one(compiled(name).option.geo, "geo")
    const points = edge("geometry.points")
    expect(points.left).toBe(8 + Math.ceil(28 + INK.mark))
    expect(points.right).toBe(points.left)
    expect(points.top).toBe(points.left)
    const lines = edge("geometry.lines")
    expect([lines.left, lines.right, lines.top]).toEqual([8 + 3, 8 + 3, 8 + 3])
    expect(edge("geometry.choropleth").left).toBe(8)
  })
})

describe("table cases of the file door", () => {
  it.each(["area", "bar", "heatmap", "line", "stacked_bar.facet"])("table.%s compiles", (name) => {
    expect(() => compiled(`table.${name}`)).not.toThrow()
  })
})
