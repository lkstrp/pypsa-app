/**
 * Facets: one table fanned out into panels on ECharts grids, titled by the facet's display names.
 * The panels share the time axis and, unless the encoding gives each its own (`facet_axes` "own",
 * panels of different sizes such as sectors), the value axis.
 */
import type { GridComponentOption, TitleComponentOption } from "echarts"
import {
  clampHeight,
  GRID_LEFT,
  niceBounds,
  tiltInset,
  type Bounds,
  type CartesianAxis,
} from "./axes"
import { barLayout, barPanel } from "./bar"
import { durationPanel } from "./duration-curve"
import { axisScale, type AxisScale } from "../format"
import { scaleLabel, wrapLabel } from "./labels"
import { houseLegend } from "./legend"
import { linePanel } from "./line"
import { applyReferenceLines, isValueLine } from "./reference-lines"
import {
  columnIndex,
  label,
  panelValues,
  seriesDimension,
  seriesGroups,
  xLabels,
  type Frame,
} from "./series"
import { applyTheme, FONT, titleStyle } from "./theme"
import { nonZero, tableTooltip } from "./tooltip"
import type {
  CartesianSeries,
  Compiled,
  CompileOptions,
  Encoding,
  Panel,
  TablePayload,
} from "./types"

export const FACET_FORMS = [
  "bar",
  "stacked_bar",
  "stacked",
  "delta",
  "line",
  "area",
  "duration_curve",
] as const
export type FacetForm = (typeof FACET_FORMS)[number]

export const isFacetForm = (form: string): form is FacetForm =>
  (FACET_FORMS as readonly string[]).includes(form)

const BAR_FORMS: readonly FacetForm[] = ["bar", "stacked_bar", "stacked", "delta"]
/** Forms whose value axis must include zero. */
const ZERO_FORMS: readonly FacetForm[] = ["bar", "stacked_bar", "stacked", "delta", "area"]

export const TITLE_PX = 24
/** The second line of a panel title that is too long for its column, in px. */
const TITLE_LINE_PX = 14
export const UNIT_PX = 20
export const PANEL_PX = 200
export const GAP_PX = 12
export const CELL_PX = TITLE_PX + UNIT_PX + PANEL_PX + GAP_PX
const MARGIN_PX = 8
/** Grid width left empty to the right of each panel, in percent of the chart. */
const RIGHT_PCT = 3

const pct = (value: number) => `${Number(value.toFixed(4))}%`

function filterRows(frame: Frame, column: string, value: string): Frame {
  const index = columnIndex(frame, column)
  return {
    columns: frame.columns,
    rows: frame.rows.filter((row) => label(row[index]) === value),
  }
}

/** A series' `(x key, value)` points, missing values dropped. */
function points(series: CartesianSeries): [string | number, number][] {
  const out: [string | number, number][] = []
  ;(series.data ?? []).forEach((item, i) => {
    if (typeof item === "number") out.push([i, item])
    else if (Array.isArray(item)) {
      const [key, value] = item
      if (typeof value === "number" && (typeof key === "string" || typeof key === "number"))
        out.push([key, value])
    } else if (
      item &&
      typeof item === "object" &&
      !(item instanceof Date) &&
      typeof item.value === "number"
    )
      out.push([i, item.value])
  })
  return out
}

/** The lowest and highest value any panel draws, stacks summed per x, zero included for bars and areas. */
function extent(panels: Panel[], form: FacetForm): [number, number] | null {
  const lows: number[] = []
  const highs: number[] = []
  for (const panel of panels) {
    const stacks = new Map<string, [number, number]>()
    for (const series of panel.series) {
      for (const [key, value] of points(series)) {
        if (series.stack) {
          const slot = stacks.get(`${series.stack}\u0000${key}`) ?? [0, 0]
          slot[value < 0 ? 0 : 1] += value
          stacks.set(`${series.stack}\u0000${key}`, slot)
        } else {
          lows.push(value)
          highs.push(value)
        }
      }
    }
    for (const [negative, positive] of stacks.values()) {
      lows.push(negative)
      highs.push(positive)
    }
  }
  if (lows.length === 0) return null
  const low = Math.min(...lows)
  const high = Math.max(...highs)
  return ZERO_FORMS.includes(form) ? [Math.min(low, 0), Math.max(high, 0)] : [low, high]
}

/** The bounds, with the scale's unit name and tick labels so the panels sharing them read alike. */
const withBounds = (axis: CartesianAxis, bounds: Bounds, scale: AxisScale): CartesianAxis =>
  axis.type === "value"
    ? {
        ...axis,
        name: scale.unit,
        axisLabel: { ...axis.axisLabel, formatter: scaleLabel<number>(scale) },
        min: bounds.min,
        max: bounds.max,
        interval: bounds.interval,
      }
    : axis

const withTimeExtent = (axis: CartesianAxis, first: string, last: string): CartesianAxis =>
  axis.type === "time" ? { ...axis, min: first, max: last } : axis

const unnamed = (axis: CartesianAxis): CartesianAxis => ({ ...axis, name: "" })

export function compileFacets(
  payload: TablePayload,
  options: CompileOptions,
  form: FacetForm,
): Compiled {
  const { data, unit } = payload
  const enc: Encoding = data.encoding
  const facet = enc.facet
  if (!facet) throw new Error("facets need a facet column")
  const { palette, width } = options
  const order =
    facet === "network"
      ? payload.networks.map((network) => network.id)
      : facet === "sector"
        ? Object.keys(palette.theme.sectors)
        : undefined
  const values = panelValues(data, facet, order)
  const own = enc.facet_axes === "own"
  const inner: Encoding = {
    x: enc.x,
    series: enc.series,
    x_order: enc.x_order,
    series_order: enc.series_order,
    time: enc.time,
    facet: null,
    facet_axes: "shared",
    layout: "overlay",
  }
  const count = values.length
  const cols = count === 1 ? 1 : count === 2 || count === 4 ? 2 : 3
  const rows = Math.ceil(count / cols)

  const legendNames = enc.series ? seriesGroups(data, inner).map((group) => group.name) : []
  const legend = houseLegend(
    legendNames,
    (name) => palette.nameFor(name, seriesDimension(enc)),
    width,
    palette.theme,
  )
  // A panel name too long for its column takes a second line, and every panel makes room for it.
  const titles = values.map((value) =>
    wrapLabel(palette.nameFor(value, facet), width / cols - MARGIN_PX, 2, FONT.text),
  )
  const wrapped = titles.some((text) => text.includes("\n"))
  const titlePx = TITLE_PX + (wrapped ? TITLE_LINE_PX : 0)
  const height =
    options.height ?? clampHeight(rows * (CELL_PX - TITLE_PX + titlePx) + MARGIN_PX) + legend.height
  const cell = (height - legend.height - MARGIN_PX) / rows
  const panelPx = Math.round(cell - titlePx - UNIT_PX - GAP_PX)

  const plotWidth = Math.round((width * (100 / cols - RIGHT_PCT)) / 100)
  // Categories and the bar orientation come from the whole table, so panels compare.
  const stacked = form === "stacked_bar" || form === "stacked" || form === "delta"
  const layout = BAR_FORMS.includes(form)
    ? barLayout(data, enc, palette.nameFor, Boolean(payload.definition.style?.sort))
    : undefined
  const categories = enc.time ? undefined : xLabels(data, enc)
  const horizontal = layout?.horizontal ?? false
  // Value labels read their panel's scale when they draw, after the panels fix it.
  const scales: AxisScale[] = []
  const lone = seriesGroups(data, inner).length === 1
  const refs = (enc.reference_lines ?? []).filter((line) => line.axis === "primary")
  const withLines = (panel: Panel): Panel => {
    applyReferenceLines(panel.series, refs, unit, enc, palette, {
      horizontalBars: horizontal,
    })
    return panel
  }
  const panels = values.map((value, index): Panel => {
    const part = filterRows(data, facet, value)
    if (layout) {
      return withLines(
        barPanel(part, inner, unit, palette, {
          stacked,
          layout,
          cols,
          plotWidth,
          lone,
          labelScale: () => {
            const scale = scales[index]
            if (!scale) throw new Error("facet value labels read the scale before it was set")
            return scale
          },
        }),
      )
    }
    if (form === "duration_curve")
      return durationPanel(part, inner, unit, palette, enc.reference_lines ?? [])
    return withLines(
      linePanel(part, inner, unit, palette, {
        area: form === "area",
        categories,
        cols,
        plotWidth,
      }),
    )
  })

  // ECharts drops a mark line outside the axis, so the bounds stretch to every reference value.
  const refValues = refs.filter(isValueLine).map((line) => Number(line.value))
  // A scale from the data extent (not the rounded-up bounds, so 990 MW stays MW as it does
  // unfaceted), so tick labels and the unit name agree.
  const axisFor = (group: Panel[]): { bounds?: Bounds; scale: AxisScale } => {
    const range = extent(group, form)
    return {
      bounds: range
        ? niceBounds(Math.min(range[0], ...refValues), Math.max(range[1], ...refValues))
        : undefined,
      scale: axisScale(range ? Math.max(Math.abs(range[0]), Math.abs(range[1])) : 0, unit),
    }
  }
  const sharedAxis = own ? undefined : axisFor(panels)
  const axes = panels.map((panel) => sharedAxis ?? axisFor([panel]))
  axes.forEach((axis, i) => (scales[i] = axis.scale))
  const stamps = enc.time
    ? panels.flatMap((panel) =>
        panel.series.flatMap((series) => points(series).map(([key]) => String(key))),
      )
    : []
  const sorted = [...stamps].sort()
  const timeExtent: [string, string] | undefined = sorted.length
    ? [sorted[0], sorted[sorted.length - 1]]
    : undefined

  const grids: GridComponentOption[] = []
  const headings: TitleComponentOption[] = []
  const xAxes: CartesianAxis[] = []
  const yAxes: CartesianAxis[] = []
  const series: CartesianSeries[] = []
  panels.forEach((panel, i) => {
    const row = Math.floor(i / cols)
    const col = i % cols
    const left = pct((100 * col) / cols)
    const top = Math.round(row * cell)
    const inset = cols === 1 && !horizontal && categories ? tiltInset(categories, plotWidth) : 0
    grids.push({
      left: inset ? Math.max(inset, GRID_LEFT) : col === 0 ? MARGIN_PX : left,
      width: pct(100 / cols - RIGHT_PCT),
      top: top + titlePx + UNIT_PX,
      height: panelPx,
      containLabel: true,
    })
    headings.push({
      text: titles[i],
      left,
      top,
      textStyle: {
        ...titleStyle(palette.theme),
        ...(wrapped && { lineHeight: TITLE_LINE_PX }),
      },
    })
    const bottomRow = i + cols >= count
    // Each panel names its own unit when its axis is its own.
    const keepsUnit = own || (horizontal ? bottomRow : col === 0)
    const { bounds, scale } = axes[i]
    let xAxis: CartesianAxis = { ...panel.xAxis, gridIndex: i }
    let yAxis: CartesianAxis = { ...panel.yAxis, gridIndex: i }
    // The value-axis side only: a duration curve's x is a value axis of shares.
    if (bounds) {
      if (horizontal) xAxis = withBounds(xAxis, bounds, scale)
      else yAxis = withBounds(yAxis, bounds, scale)
    }
    if (timeExtent) xAxis = withTimeExtent(xAxis, ...timeExtent)
    if (!keepsUnit) {
      if (horizontal) xAxis = unnamed(xAxis)
      else yAxis = unnamed(yAxis)
    }
    if (form === "duration_curve" && !bottomRow) xAxis = unnamed(xAxis)
    xAxes.push(xAxis)
    yAxes.push(yAxis)
    for (const item of panel.series) {
      series.push({
        ...item,
        xAxisIndex: i,
        yAxisIndex: i,
        ...(item.stack && { stack: `${item.stack}-${i}` }),
      })
    }
  })

  const option = applyTheme(
    {
      title: headings,
      grid: grids,
      xAxis: xAxes,
      yAxis: yAxes,
      ...(legend.legend && { legend: legend.legend }),
      tooltip: tableTooltip(
        enc,
        palette,
        unit,
        layout ? "shadow" : "cross",
        undefined,
        undefined,
        form === "area" ? nonZero : undefined,
      ),
      series,
    },
    palette.theme,
  )
  return { option, height }
}
