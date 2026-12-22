/**
 * The theme's chrome on the option, applied by every compiler through `applyTheme`; no ECharts theme is registered.
 */
import type { EChartsOption, MarkLineComponentOption, TooltipComponentOption } from "echarts"
import type { ChartStyle } from "@/lib/chart-style"

/** Every text style: the chart font at `size` in `color`, the ink by default. */
export function textStyle(
  style: ChartStyle,
  size: number = style.font.text,
  color: string = style.colors.ink,
): { fontFamily: string; fontSize: number; color: string } {
  return { fontFamily: style.font.family, fontSize: size, color }
}

/** The option on a transparent ground (the card shows through) with the house text style for every text the parts do not style. */
export function applyTheme(option: EChartsOption, style: ChartStyle): EChartsOption {
  return { backgroundColor: style.colors.none, textStyle: textStyle(style), ...option }
}

export interface AxisChrome {
  axisLabel: ReturnType<typeof textStyle>
  nameTextStyle: ReturnType<typeof textStyle>
  axisLine: { show: boolean; lineStyle?: { color: string; width: number } }
  axisTick: { show: boolean; length?: number; lineStyle?: { color: string; width: number } }
  splitLine: { show: boolean; lineStyle?: { color: string; width: number; type: "solid" } }
}

/** A category or time axis: the ink spine with steel ticks, no grid, muted labels and name. */
export function categoryAxisChrome(style: ChartStyle): AxisChrome {
  return {
    axisLabel: textStyle(style, style.font.text, style.colors.muted),
    nameTextStyle: textStyle(style, style.font.text, style.colors.muted),
    axisLine: { show: true, lineStyle: { color: style.colors.ink, width: style.ink.outline } },
    axisTick: {
      show: true,
      length: style.ink.tick,
      lineStyle: { color: style.colors.steel, width: style.ink.seam },
    },
    splitLine: { show: false },
  }
}

/** A value or log axis: the pale solid grid, no line or ticks, muted labels and name. */
export function valueAxisChrome(style: ChartStyle): AxisChrome {
  return {
    axisLabel: textStyle(style, style.font.text, style.colors.muted),
    nameTextStyle: textStyle(style, style.font.text, style.colors.muted),
    axisLine: { show: false },
    axisTick: { show: false },
    splitLine: {
      show: true,
      lineStyle: { color: style.colors.pale, width: style.ink.seam, type: "solid" },
    },
  }
}

/** The card a tooltip is drawn on: the surface, a steel-light border, the house text. */
export function tooltipCard(style: ChartStyle): TooltipComponentOption {
  return {
    backgroundColor: style.colors.surface,
    borderColor: style.colors.steelLight,
    borderWidth: style.marks.tooltip.border,
    padding: [...style.marks.tooltip.padding],
    textStyle: textStyle(style),
  }
}

/** A reference line: no symbols, silent, unanimated, muted end label over a surface halo. */
export function markLineStyle(style: ChartStyle): MarkLineComponentOption {
  return {
    symbol: "none",
    silent: true,
    animation: false,
    lineStyle: { color: style.colors.muted, width: style.ink.mark, type: "solid" },
    label: {
      ...textStyle(style, style.font.text, style.colors.muted),
      position: "insideEndTop",
      textBorderColor: style.colors.surface,
      textBorderWidth: style.ink.halo,
    },
  }
}

/** The strip under a bar chart's baseline, two mark lines, `horizontal` putting zero on the x axis. */
export function groundStrip(style: ChartStyle, horizontal = false): MarkLineComponentOption {
  const zero = horizontal ? { xAxis: 0 } : { yAxis: 0 }
  const line = (color: string, width: number) => ({
    ...zero,
    lineStyle: { color, width, type: "solid" as const },
  })
  return {
    symbol: "none",
    silent: true,
    animation: false,
    label: { show: false },
    data: [
      line(style.colors.ink, style.ink.groundInk),
      line(style.colors.steelLight, style.ink.groundCore),
    ],
  }
}

/** A panel title: the house text, medium weight. */
export function titleStyle(style: ChartStyle): {
  fontFamily: string
  fontSize: number
  fontWeight: number
  color: string
} {
  return { ...textStyle(style), fontWeight: style.font.emphasis }
}

/** Land a step off the ground, not ECharts' mid-grey, and a hairline border. */
export function landStyle(style: ChartStyle): {
  areaColor: string
  borderColor: string
  borderWidth: number
} {
  return {
    areaColor: style.colors.land,
    borderColor: style.colors.landBorder,
    borderWidth: style.ink.hairline,
  }
}

/** The card ground a treemap's level bands and the gaps between cells take. */
export function groundStyle(style: ChartStyle): { color: string; borderColor: string } {
  return { color: style.colors.surface, borderColor: style.colors.surface }
}

/** The ramp a heatmap's visualMap colours by: sequential, or diverging once the data crosses zero. */
export function ramp(style: ChartStyle, diverging: boolean): string[] {
  return diverging ? style.colors.diverging : style.colors.sequential
}
