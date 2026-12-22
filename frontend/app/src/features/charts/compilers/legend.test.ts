import { describe, expect, it } from "vitest"
import { chartStyle } from "@/lib/chart-style"
import { houseLegend, legendHeight, legendRows } from "./legend"

const style = chartStyle(false)
const names = (n: number) => Array.from({ length: n }, (_, i) => `carrier number ${i}`)

describe("legendRows", () => {
  it("wraps labels into as many rows as the width needs, never fewer", () => {
    expect(legendRows([], 720, style)).toBe(0)
    expect(legendRows(["onwind", "solar"], 720, style)).toBe(1)
    // Forty-six carrier names of this length cannot fit on one 720px row.
    const rows = legendRows(names(46), 720, style)
    expect(rows).toBeGreaterThanOrEqual(6)
    // Half the width, about twice the rows.
    expect(legendRows(names(46), 360, style)).toBeGreaterThanOrEqual(2 * rows - 1)
  })

  it("measures capitals wider than lowercase of the same length", () => {
    // 20 labels of 10 glyphs: lowercase fits more per row than capitals do.
    const lower = Array.from({ length: 20 }, () => "abcdeabcde")
    const upper = Array.from({ length: 20 }, () => "ABCDEABCDE")
    expect(legendRows(upper, 400, style)).toBeGreaterThan(legendRows(lower, 400, style))
    // Narrow glyphs (i, l, space) take less than the 0.57 lowercase default.
    const narrow = Array.from({ length: 20 }, () => "illilillil")
    expect(legendRows(narrow, 400, style)).toBeLessThan(legendRows(lower, 400, style))
  })

  it("never overestimates room: one label wider than the chart still takes one row each", () => {
    expect(legendRows(["a".repeat(200), "b".repeat(200)], 300, style)).toBe(2)
  })
})

describe("legendHeight", () => {
  it("is zero without rows and grows per row with the gap and padding", () => {
    expect(legendHeight(0, style)).toBe(0)
    expect(legendHeight(1, style)).toBe(11 + 10)
    expect(legendHeight(3, style)).toBe(3 * 11 + 2 * 12 + 10)
  })
})

describe("houseLegend", () => {
  const theme = style.colors
  const nameFor = (name: string) => (name === "onwind" ? "Onshore Wind" : name)

  it("is the bottom, plain, square-swatch legend over the raw ids with display names", () => {
    const block = houseLegend(["onwind", "solar"], nameFor, 720, style)
    expect(block.legend).toMatchObject({
      type: "plain",
      icon: "rect",
      itemWidth: 10,
      itemHeight: 10,
      itemGap: 12,
      itemStyle: { borderColor: theme.ink, borderWidth: 1 },
      bottom: 0,
      left: 0,
    })
    expect(block.legend?.data).toEqual(["onwind", "solar"])
    const formatter = block.legend?.formatter
    expect(typeof formatter === "function" && formatter("onwind")).toBe("Onshore Wind")
    expect(block.legend?.textStyle).toMatchObject({ color: theme.ink, fontSize: 11 })
    expect(block.height).toBe(legendHeight(1, style))
  })

  it("is nothing without names, and counts rows over the display names", () => {
    expect(houseLegend([], nameFor, 720, style)).toEqual({ legend: undefined, height: 0 })
    const short = houseLegend(["a", "b", "c"], () => "x", 200, style).height
    const long = houseLegend(
      ["a", "b", "c"],
      () => "a very long display name for this carrier",
      200,
      style,
    ).height
    expect(long).toBeGreaterThan(short)
  })
})

describe("legendRows at a phone width", () => {
  it("fits four short carrier names on one row of 311px", () => {
    expect(legendRows(["Gas", "Wind", "AC", "DC"], 311, style)).toBe(1)
  })
})
