import { describe, expect, it } from "vitest"
import type { EChartsOption } from "echarts"
import fixture from "@fixtures/echarts_patches.json"
import { applyPatch, filterPatch } from "./patch"

interface Fixture {
  accepted: { name: string; patch: Record<string, unknown> }[]
  refused: { name: string; patch: Record<string, unknown>; path: string }[]
}
const cases = fixture as unknown as Fixture

describe("filterPatch parity with the backend", () => {
  it.each(cases.accepted)("keeps every path of $name", ({ patch }) => {
    const { dropped } = filterPatch(patch)
    expect(dropped).toEqual([])
  })

  it.each(cases.refused)("drops $path for $name", ({ patch, path }) => {
    expect(filterPatch(patch).dropped).toContain(path)
  })

  it("keeps the rest when one leaf is refused", () => {
    const { kept, dropped } = filterPatch({
      series: [{ name: "wind", symbol: "nope", symbolSize: 4 }],
    })
    expect(dropped).toEqual(["series[0].symbol"])
    expect(kept).toEqual({ series: [{ name: "wind", symbolSize: 4 }] })
  })
})

const option = (): EChartsOption => ({
  legend: { show: true },
  grid: [{ left: 1 }, { left: 2 }],
  xAxis: { type: "category" },
  yAxis: [{ type: "value" }, { type: "value" }],
  series: [
    { name: "wind", type: "line", data: [1] },
    { name: "solar", type: "line", data: [2] },
  ],
})

describe("filterPatch edge cases", () => {
  it("refuses keys that only exist on Object.prototype", () => {
    for (const key of ["constructor", "toString", "valueOf", "hasOwnProperty"]) {
      const { kept, dropped } = filterPatch({ [key]: "x" })
      expect(Object.keys(kept)).toEqual([])
      expect(dropped).toEqual([key])
    }
  })

  it("drops a series entry whose name was refused", () => {
    const { kept } = filterPatch({ series: [{ name: "<b>", itemStyle: { color: "red" } }] })
    expect(kept.series ?? []).toEqual([])
    const out = applyPatch({ series: [{ type: "line" }] } as EChartsOption, {
      series: [{ name: "<b>", itemStyle: { color: "red" } }],
    })
    expect(out.series).toEqual([{ type: "line" }])
  })

  it("reports nothing dropped for an empty patch", () => {
    expect(filterPatch({})).toEqual({ kept: {}, dropped: [] })
  })
})

describe("filterPatch colour strings", () => {
  // U+0663 is a digit outside ASCII, so the pattern fails only at the very end.
  it.each([64, 3999])("drops a long digit run of %i characters in time", (length) => {
    const run = "1".repeat(Math.floor((length - "rgb(,,\u0663".length) / 3))
    const color = `rgb(${run},${run},${run}\u0663`
    const start = performance.now()
    const { dropped } = filterPatch({ series: [{ name: "wind", itemStyle: { color } }] })
    expect(performance.now() - start).toBeLessThan(1500)
    expect(dropped).toContain("series[0].itemStyle.color")
  })

  it("keeps a colour at the length limit and drops one over it", () => {
    const colorOf = (length: number) => `rgb(1,2,${"3".padEnd(length - "rgb(1,2,)".length, " ")})`
    const patch = (color: string) => ({ series: [{ name: "wind", itemStyle: { color } }] })
    expect(filterPatch(patch(colorOf(64))).dropped).toEqual([])
    expect(filterPatch(patch(colorOf(65))).dropped).toEqual(["series[0].itemStyle.color"])
  })
})

describe("applyPatch", () => {
  it("lands a dashed lineStyle on its series only", () => {
    const out = applyPatch(option(), { series: [{ name: "wind", lineStyle: { type: "dashed" } }] })
    const series = out.series as { lineStyle?: unknown }[]
    expect(series[0].lineStyle).toEqual({ type: "dashed" })
    expect(series[1].lineStyle).toBeUndefined()
  })

  it("hits the second yAxis by index", () => {
    const out = applyPatch(option(), { yAxis: [{ type: "bogus" }, { min: 5 }] })
    expect(out.yAxis).toEqual([{ type: "value" }, { type: "value", min: 5 }])
  })

  it("treats a single xAxis object as entry 0 and keeps its shape", () => {
    const out = applyPatch(option(), { xAxis: { name: "Hour" } })
    expect(out.xAxis).toEqual({ type: "category", name: "Hour" })
  })

  it("patches every grid entry", () => {
    const out = applyPatch(option(), { grid: { left: 50 } })
    expect(out.grid).toEqual([{ left: 50 }, { left: 50 }])
  })

  it("drops a series entry without a match", () => {
    const out = applyPatch(option(), { series: [{ name: "gas", symbol: "circle" }] })
    expect(out.series).toEqual(option().series)
  })

  it("replaces leaf arrays", () => {
    const base = option()
    ;(base.series as { markLine?: unknown }[])[0].markLine = { data: [{ yAxis: 1 }, { yAxis: 2 }] }
    const out = applyPatch(base, { series: [{ name: "wind", markLine: { data: [{ yAxis: 9 }] } }] })
    expect((out.series as { markLine: unknown }[])[0].markLine).toEqual({ data: [{ yAxis: 9 }] })
  })

  it("leaves the legend untouched and does not mutate the input", () => {
    const base = option()
    const out = applyPatch(base, { legend: { show: false }, animation: false })
    expect(out.legend).toEqual({ show: true })
    expect(out.animation).toBe(false)
    expect(base.animation).toBeUndefined()
  })

  it("returns the option when there is no patch", () => {
    expect(applyPatch(option(), null)).toEqual(option())
  })
})

describe("applyPatch on a category axis", () => {
  const categories = ["a", "b", "c"]
  // A named constant, since ECharts' types list no `interval` on a category axis.
  const hours = {
    type: "category" as const,
    data: categories,
    interval: 0,
    axisLabel: { interval: 2 },
  }
  const axes = (): EChartsOption => ({
    xAxis: { ...hours },
    yAxis: [{ type: "value" }, { type: "category", data: categories }],
  })
  const huge = { min: -1e12, max: 1e12, interval: 1e-9 }

  it("holds min and max to the categories and drops the axis interval", () => {
    const out = applyPatch(axes(), { xAxis: huge })
    expect(out.xAxis).toEqual({
      type: "category",
      data: categories,
      min: 0,
      max: 2,
      axisLabel: { interval: 2 },
    })
  })

  it("holds both ends of the range, whichever side a bound overshoots", () => {
    const out = applyPatch(axes(), { xAxis: { min: 1e12, max: -1e12 } })
    expect(out.xAxis).toMatchObject({ min: 2, max: 0 })
  })

  it("keeps any finite bound and interval on a value axis", () => {
    const out = applyPatch(axes(), { yAxis: huge })
    expect((out.yAxis as unknown[])[0]).toEqual({ type: "value", ...huge })
  })

  it("matches a second axis by index and leaves the others alone", () => {
    const out = applyPatch(axes(), { yAxis: [{ type: "bogus" }, huge] })
    expect(out.yAxis).toEqual([
      { type: "value" },
      { type: "category", data: categories, min: 0, max: 2 },
    ])
    expect(out.xAxis).toEqual(axes().xAxis)
  })

  it("leaves an axis alone when the whole patch entry is refused", () => {
    const out = applyPatch(axes(), { xAxis: { type: "bogus" } })
    expect(out.xAxis).toEqual(axes().xAxis)
  })

  it("holds an axis the patch turns into a category axis", () => {
    const base: EChartsOption = { xAxis: { type: "value", data: categories } as object }
    const out = applyPatch(base, { xAxis: { type: "category", ...huge } })
    expect(out.xAxis).toEqual({ type: "category", data: categories, min: 0, max: 2 })
  })

  it("holds an axis that is a category axis only because it has data", () => {
    const out = applyPatch({ xAxis: { data: categories } }, { xAxis: huge })
    expect(out.xAxis).toEqual({ data: categories, min: 0, max: 2 })
  })

  it.each([
    ["no", {}],
    ["empty", { data: [] }],
  ])("drops min and max with %s category data", (_, data) => {
    const out = applyPatch(
      { xAxis: { type: "value", ...data } },
      { xAxis: { type: "category", ...huge } },
    )
    expect(out.xAxis).toEqual({ type: "category", ...data })
  })
})
