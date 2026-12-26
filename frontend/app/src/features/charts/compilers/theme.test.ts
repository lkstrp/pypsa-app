import { describe, expect, it } from "vitest"
import { chartStyle } from "@/lib/chart-style"
import {
  applyTheme,
  groundStrip,
  markLineStyle,
  ramp,
  textStyle,
  titleStyle,
  tooltipCard,
} from "./theme"

const { family: CHART_FONT } = chartStyle(false).font

describe("applyTheme", () => {
  it.each([false, true])("sets a transparent ground and the theme ink (dark: %s)", (isDark) => {
    const style = chartStyle(isDark)
    const theme = style.colors
    const option = applyTheme({ series: [] }, style)
    expect(option.backgroundColor).toBe("transparent")
    expect(option.textStyle?.color).toBe(theme.ink)
    expect(option.series).toEqual([])
  })
})

describe("font and ink constants", () => {
  it("name the chart face with single quotes and the house sizes and strokes", () => {
    expect(CHART_FONT).toBe("'IBM Plex Sans', 'Helvetica Neue', Helvetica, Arial, sans-serif")
    expect(CHART_FONT).not.toContain('"')
    expect(chartStyle(false).font).toMatchObject({
      text: 11,
      amount: 9.5,
      credit: 8.5,
      emphasis: 500,
    })
    expect(chartStyle(false).ink).toMatchObject({
      outline: 1.4,
      mark: 1.15,
      seam: 0.86,
      edge: 1.5,
      radius: 2,
      halo: 2.5,
      stackOpacity: 0.88,
      tick: 3.6,
      groundInk: 6,
      groundCore: 3.4,
    })
  })
})

describe("textStyle", () => {
  it("is the chart font at 11 in the ink, with size and colour overridable", () => {
    const style = chartStyle(false)
    const theme = style.colors
    expect(textStyle(style)).toEqual({ fontFamily: CHART_FONT, fontSize: 11, color: theme.ink })
    expect(textStyle(style, 9.5, theme.muted)).toEqual({
      fontFamily: CHART_FONT,
      fontSize: 9.5,
      color: theme.muted,
    })
  })

  it("is set at the root by applyTheme, and titles are medium weight at 11", () => {
    const style = chartStyle(true)
    const theme = style.colors
    expect(applyTheme({}, style).textStyle).toEqual(textStyle(style))
    expect(titleStyle(style)).toEqual({
      fontFamily: CHART_FONT,
      fontSize: 11,
      fontWeight: 500,
      color: theme.ink,
    })
  })
})

describe("tooltipCard", () => {
  it("is the surface card with a steel-light border, padded 6 by 9", () => {
    const style = chartStyle(false)
    const theme = style.colors
    expect(tooltipCard(style)).toMatchObject({
      backgroundColor: theme.surface,
      borderColor: theme.steelLight,
      borderWidth: 1,
      padding: [6, 9],
      textStyle: textStyle(style),
    })
  })
})

describe("markLineStyle and groundStrip", () => {
  it("draws a silent, unanimated, symbol-less 1.15 line with a muted haloed end label", () => {
    const style = chartStyle(false)
    const theme = style.colors
    expect(markLineStyle(style)).toMatchObject({
      symbol: "none",
      silent: true,
      animation: false,
      lineStyle: { width: 1.15 },
      label: { position: "insideEndTop", color: theme.muted, textBorderColor: theme.surface },
    })
  })

  it("is an ink line at zero with a steel-light core, on the value axis of the orientation", () => {
    const style = chartStyle(false)
    const theme = style.colors
    const strip = groundStrip(style)
    expect(strip.data).toEqual([
      { yAxis: 0, lineStyle: { color: theme.ink, width: 6, type: "solid" } },
      { yAxis: 0, lineStyle: { color: theme.steelLight, width: 3.4, type: "solid" } },
    ])
    expect(strip).toMatchObject({ symbol: "none", silent: true, animation: false })
    expect(groundStrip(style, true).data?.[0]).toMatchObject({ xAxis: 0 })
  })
})

describe("ramp", () => {
  it("is the sequential ramp, or the diverging one across zero", () => {
    const style = chartStyle(false)
    const theme = style.colors
    expect(ramp(style, false)).toBe(theme.sequential)
    expect(ramp(style, true)).toBe(theme.diverging)
  })
})
