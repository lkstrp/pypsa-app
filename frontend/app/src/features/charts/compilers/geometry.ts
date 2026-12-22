/** Vector input files: polygons as a choropleth or outline, points as scatter, lines as polylines, over a map frame. */
import type { LinesSeriesOption, MapSeriesOption, ScatterSeriesOption, SeriesOption } from "echarts"
import { PIE_MAX_RADIUS_PX, lineWidths } from "@/lib/chart-style"
import {
  TOTAL,
  categoriesOf,
  categoryKey,
  encodeGeometry,
  linesOf,
  pointSizing,
  pointsOf,
} from "@/lib/geo-core"
import { clampHeight } from "./axes"
import { houseLegend } from "./legend"
import {
  boundingCoords,
  featureCollection,
  frameMap,
  geoComponent,
  layoutBox,
  valueScale,
  Z_MARK,
} from "./maps"
import { applyTheme } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, Compiler } from "./types"

const HEIGHT = 480
/** Above this many points an ink rim on each turns the map dark; they get a hairline in the card's ground instead. */
const DENSE_POINTS = 300

export const compileGeometry: Compiler<"geometry"> = (payload, options) => {
  const { data, definition } = payload
  const { palette } = options
  const { style } = palette
  const query = definition.source === "geometry" ? definition.query : null
  const {
    unit,
    features,
    names,
    values: featureValues,
    scale: scaleSpec,
  } = encodeGeometry(payload, query)
  const tooltipName = (name: string) => escapeHtml(name)
  let series: SeriesOption[]
  let extra: Record<string, unknown> = {}
  let reserve = 0
  let pad = 0

  if (data.geometry === "polygon") {
    const outline = {
      areaColor: palette.style.colors.none,
      borderColor: palette.style.colors.ink,
      borderWidth: style.ink.mark,
    }
    const rows = featureValues.flatMap((value, i) =>
      value === null ? [] : [{ name: names[i]!, value }],
    )
    const scale = scaleSpec ? valueScale({ ...scaleSpec, style: palette.style }) : null
    reserve = scale?.reserve ?? 0
    const layer: MapSeriesOption = {
      type: "map",
      map: data.key,
      roam: false,
      boundingCoords: boundingCoords(data.bbox),
      ...layoutBox(reserve),
      data: rows,
      label: { show: false },
      emphasis: { disabled: true },
      select: { disabled: true },
      itemStyle: scale
        ? {
            areaColor: palette.style.colors.none,
            borderColor: palette.style.colors.landBorder,
            borderWidth: style.ink.hairline,
          }
        : outline,
    }
    series = [layer]
    if (scale) extra = { visualMap: scale.visualMap }
    extra.tooltip = itemTooltip(
      (p) => `${tooltipName(p.name)} ${formatValue(numberAt(p, 0), unit)}`,
      palette.style,
    )
  } else if (data.geometry === "point") {
    const located = features.flatMap((feature, index) =>
      pointsOf(feature).map((at) => ({ feature, index, at })),
    )
    const values = located.map(({ index }) => featureValues[index] ?? 0)
    const sizing = pointSizing(values, {
      hasValue: Boolean(data.value),
      maxRadiusPx: PIE_MAX_RADIUS_PX,
      fallbackRadiusPx: style.marks.geometry.point / 2,
    })
    const byCategory = new Map<string, number[]>()
    located.forEach(({ feature }, i) => {
      const key = categoryKey(feature, data.category)
      const indices = byCategory.get(key)
      if (indices) indices.push(i)
      else byCategory.set(key, [i])
    })
    const categories = categoriesOf(
      located.map(({ feature }) => feature),
      data.category,
    )
    const dense = located.length > DENSE_POINTS
    const size = (value: unknown): number =>
      2 * sizing.radiusOf(Array.isArray(value) ? Number(value[2]) : 0)
    const legendBlock = data.category
      ? houseLegend(
          categories,
          (c) => palette.nameFor(c, data.category!),
          options.width,
          palette.style,
        )
      : undefined
    reserve = legendBlock?.height ?? 0
    pad = Math.ceil(sizing.maxRadiusPx + style.ink.mark)
    series = categories.map((category): ScatterSeriesOption => ({
      type: "scatter",
      name: category,
      coordinateSystem: "geo",
      z: Z_MARK,
      symbolSize: size,
      itemStyle: {
        color: palette.colorFor(category, data.category ?? TOTAL),
        ...(dense
          ? {
              borderColor: palette.style.colors.surface,
              borderWidth: style.marks.geometry.denseRim,
            }
          : { borderColor: palette.style.colors.ink, borderWidth: style.ink.mark }),
      },
      emphasis: { disabled: true },
      data: (byCategory.get(category) ?? []).map((i) => {
        const { index, at } = located[i]!
        return { name: names[index]!, value: [at[0], at[1], values[i]!] }
      }),
    }))
    extra.tooltip = itemTooltip((p) => {
      const value = data.value ? ` ${formatValue(numberAt(p, 2), unit)}` : ""
      return `${tooltipName(p.name)}${value}`
    }, palette.style)
    if (legendBlock?.legend)
      extra.legend = {
        ...legendBlock.legend,
        backgroundColor: palette.style.colors.surface,
      }
  } else {
    const values = featureValues
    const width = lineWidths(values)
    const layer: LinesSeriesOption = {
      type: "lines",
      coordinateSystem: "geo",
      polyline: true,
      silent: false,
      emphasis: { disabled: true },
      lineStyle: { color: palette.colorFor(TOTAL, TOTAL), opacity: style.marks.geometry.opacity },
      data: features.flatMap((feature, i) =>
        linesOf(feature).map((coords) => ({
          name: names[i]!,
          coords,
          value: values[i] ?? undefined,
          lineStyle: { width: width(values[i] ?? null) },
        })),
      ),
    }
    series = [layer]
    pad = Math.ceil(Math.max(0, ...values.map((v) => width(v))) / 2)
    extra.tooltip = itemTooltip((p) => {
      const value = numberAt(p, 0)
      return `${tooltipName(p.name)}${value === null ? "" : ` ${formatValue(value, unit)}`}`
    }, palette.style)
  }

  const frame = frameMap(
    { bbox: data.bbox, context: data.context, key: data.key, ground: payload.ground },
    palette.style,
    reserve,
  )
  const maps: NonNullable<Compiled["maps"]> = [
    ...(frame.maps ?? []),
    { key: data.key, geojson: featureCollection(features) },
  ]
  const option = applyTheme(
    {
      geo: geoComponent(data.bbox, frame.map, palette.style, reserve, pad, frame.regions),
      ...(frame.graphic && { graphic: frame.graphic }),
      ...extra,
      // the scale colours the data layer only, never the ground series before it
      ...(extra.visualMap
        ? { visualMap: { ...(extra.visualMap as object), seriesIndex: frame.series.length } }
        : {}),
      series: [...frame.series, ...series],
    },
    palette.style,
  )
  return {
    option,
    height: options.height ?? clampHeight(HEIGHT) + reserve,
    maps,
    basemap: frame.basemap,
  }
}
