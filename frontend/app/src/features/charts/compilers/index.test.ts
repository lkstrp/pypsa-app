import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import {
  FIXTURES,
  compileOptions,
  fixture,
  keysIn,
  legendOf,
  legendLabels,
  stringsIn,
} from "@/test/fixtures/charts/test-fixtures"

const cases = Object.keys(FIXTURES).sort()
/** ECharts' built-in theme name, which no compiled option may carry. */
const BUILTIN_THEME = "dark"

describe("compileChart over the gallery fixtures", () => {
  it("covers every committed fixture", () => {
    expect(cases.length).toBe(46)
  })

  it.each(cases)("compiles %s in light and dark, with no theme name and no data key", (name) => {
    for (const isDark of [false, true]) {
      const compiled = compileChart(fixture(name), compileOptions(fixture(name), isDark))
      expect(compiled.height).toBeGreaterThanOrEqual(240)
      expect(compiled.option.backgroundColor).toBe("transparent")
      expect(compiled.option.textStyle?.color).toBe(chartTheme(isDark).ink)
      expect(stringsIn(compiled.option)).not.toContain(BUILTIN_THEME)
      expect(keysIn(compiled.option).has("colorKey")).toBe(false)
      expect(keysIn(compiled.option).has("labelKey")).toBe(false)
    }
  })

  it.each(cases)("%s lays out into a given height unchanged", (name) => {
    const payload = fixture(name)
    expect(compileChart(payload, compileOptions(payload, false, { height: 577 })).height).toBe(577)
  })

  it("grows the legend rows, and the height, when the chart is narrow", () => {
    const payload = fixture("statistics.duration_curve")
    const wide = compileChart(payload, compileOptions(payload, false, { width: 1200 }))
    const narrow = compileChart(payload, compileOptions(payload, false, { width: 80 }))
    expect(legendLabels(legendOf(wide.option)).length).toBe(3)
    expect(narrow.height).toBeGreaterThan(wide.height)
  })

  it("refuses a table whose form has no table compiler", () => {
    const payload = fixture("statistics.bar")
    const bad = { ...payload, definition: fixture("sankey.sankey").definition }
    expect(() => compileChart(bad, compileOptions(bad, false))).toThrow(/sankey/)
  })

  it("holds an echarts patch on a category axis to the compiled categories", () => {
    const base = fixture("statistics.bar")
    const payload = {
      ...base,
      definition: {
        ...base.definition,
        echarts: { xAxis: { max: 1e12 }, yAxis: { min: -1e12, max: 1e12 } },
      },
    }
    const { option } = compileChart(payload, compileOptions(payload, false))
    const axes = [option.xAxis, option.yAxis].flat() as {
      type: string
      data?: unknown[]
      min?: number
      max?: number
    }[]
    const category = axes.find((axis) => axis.type === "category")!
    expect(category.max).toBe(category.data!.length - 1)
    expect(axes.find((axis) => axis.type === "value")!.max).toBe(1e12)
  })
})
