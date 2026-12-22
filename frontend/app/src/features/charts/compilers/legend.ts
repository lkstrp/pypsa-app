/**
 * The house legend below the chart, with the rows it wraps into at a width, estimated high so it never overlaps the axis.
 */
import type { LegendComponentOption } from "echarts"
import type { ChartPalette, ChartStyle } from "@/lib/chart-style"
import { nameLabel } from "./labels"
import { seriesDimension } from "./series"
import { textStyle } from "./theme"
import type { Encoding, Panel } from "./types"

/** Advance widths in em by glyph class, set above measured averages so the estimate errs high. */
const GLYPH_EM: [RegExp, number][] = [
  [/[A-Z]/, 0.74],
  [/[0-9]/, 0.58],
  [/[mw]/, 0.84],
  [/[ijl'.,:| ]/, 0.28],
  [/[ftr()-]/, 0.33],
  [/[a-z]/, 0.57],
]
const OTHER_GLYPH_EM = 0.8

/** The px `text` takes in the house face at `fontSize`, estimated glyph by glyph, rounded up. */
function textWidth(text: string, fontSize: number): number {
  let em = 0
  for (const glyph of text) em += GLYPH_EM.find(([of]) => of.test(glyph))?.[1] ?? OTHER_GLYPH_EM
  return Math.ceil(em * fontSize)
}

/** The rows the house legend wraps `labels` into at `width`. */
export function legendRows(labels: string[], width: number, style: ChartStyle): number {
  if (labels.length === 0) return 0
  const { item: size, gap, padding, iconGap } = style.marks.legend
  const usable = Math.max(1, width - 2 * padding)
  let rows = 1
  let used = 0
  for (const label of labels) {
    const item = size + iconGap + textWidth(label, style.font.text)
    const next = used === 0 ? item : used + gap + item
    if (used > 0 && next > usable) {
      rows += 1
      used = item
    } else {
      used = next
    }
  }
  return rows
}

/** The px width of the widest entry of a legend stacked in one column, padding included. */
export function legendWidth(labels: string[], style: ChartStyle): number {
  const { item, iconGap, padding } = style.marks.legend
  const widest = Math.max(
    0,
    ...labels.map((label) => item + iconGap + textWidth(label, style.font.text)),
  )
  return widest + 2 * padding
}

/** The height in px the house legend takes over `rows` rows, padding included. */
export function legendHeight(rows: number, style: ChartStyle): number {
  if (rows === 0) return 0
  const { item, gap, padding } = style.marks.legend
  return rows * Math.max(item, style.font.text) + (rows - 1) * gap + 2 * padding
}

export interface LegendBlock {
  /** The legend over the raw ids, showing display names; nothing without names. */
  legend: LegendComponentOption | undefined
  /** The px the chart grows by for it at the given width. */
  height: number
}

export function houseLegend(
  names: string[],
  nameFor: (name: string) => string,
  width: number,
  style: ChartStyle,
): LegendBlock {
  if (names.length === 0) return { legend: undefined, height: 0 }
  const { item, gap, padding, border } = style.marks.legend
  return {
    legend: {
      type: "plain",
      icon: "rect",
      itemWidth: item,
      itemHeight: item,
      itemGap: gap,
      padding,
      bottom: 0,
      left: 0,
      data: names,
      formatter: nameLabel(nameFor),
      itemStyle: { borderColor: style.colors.ink, borderWidth: border },
      textStyle: textStyle(style),
    },
    height: legendHeight(legendRows(names.map(nameFor), width, style), style),
  }
}

/** The house legend over a panel's series ids, named by the series dimension. */
export function houseLegendFor(
  panel: Panel,
  enc: Encoding,
  palette: ChartPalette,
  width: number,
): LegendBlock {
  return houseLegend(
    panel.legend,
    (name) => palette.nameFor(name, seriesDimension(enc)),
    width,
    palette.style,
  )
}
