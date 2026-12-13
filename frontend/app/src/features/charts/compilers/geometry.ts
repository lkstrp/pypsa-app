/** Vector input files: polygons as a choropleth or outline, points as scatter, lines as polylines, over a map frame. */
import type { LinesSeriesOption, MapSeriesOption, ScatterSeriesOption, SeriesOption } from "echarts"
import { radiusFor } from "@/components/map"
import {
  PIE_MAX_RADIUS_PX,
  POINT_MIN_RADIUS_PX,
  lineWidths,
  nameOf,
  numberProp,
  visibleUnit,
  type Feature,
} from "../geo-style"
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
import { applyTheme, INK } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, Compiler, GeometryData } from "./types"

const HEIGHT = 480
const POINT_PX = 8
/** Above this many points an ink rim on each turns the map dark; they get a hairline in the card's ground instead. */
const DENSE_POINTS = 300
const DENSE_RIM_PX = 0.5
const TOTAL = "total"

const featuresOf = (data: GeometryData): Feature[] => data.features as Feature[]

/** The features with a name every one of them can be matched by. */
function named(features: Feature[]): Feature[] {
  return features.map((feature, i) => ({
    ...feature,
    properties: { ...feature.properties, name: nameOf(feature, i) },
  }))
}

type Pt = [number, number]

const isPt = (c: unknown): c is Pt =>
  Array.isArray(c) && typeof c[0] === "number" && typeof c[1] === "number"

/** One point per Point, one per part of a MultiPoint. */
function pointsOf(feature: Feature): Pt[] {
  const c = feature.geometry?.coordinates
  if (feature.geometry?.type === "MultiPoint") {
    return Array.isArray(c) ? c.filter(isPt).map(([x, y]): Pt => [x, y]) : []
  }
  return isPt(c) ? [[c[0], c[1]]] : []
}

/** One polyline per LineString, one per part of a MultiLineString. */
function linesOf(feature: Feature): Pt[][] {
  const c = feature.geometry?.coordinates
  if (!Array.isArray(c)) return []
  return (feature.geometry?.type === "MultiLineString" ? c : [c]) as Pt[][]
}

const unitOf = (payload: { unit?: string | null }) => visibleUnit(payload.unit)

export const compileGeometry: Compiler<"geometry"> = (payload, options) => {
  const { data, definition } = payload
  const { palette } = options
  const unit = unitOf(payload)
  const query = definition.source === "geometry" ? definition.query : null
  const features = named(featuresOf(data))
  const tooltipName = (name: string) => escapeHtml(name)
  let series: SeriesOption[]
  let extra: Record<string, unknown> = {}
  let reserve = 0
  let pad = 0

  if (data.geometry === "polygon") {
    const outline = {
      areaColor: "transparent",
      borderColor: palette.theme.ink,
      borderWidth: INK.mark,
    }
    const rows = features.flatMap((feature, i) => {
      const value = numberProp(feature, data.value)
      return value === null ? [] : [{ name: nameOf(feature, i), value }]
    })
    const scale = data.value
      ? valueScale({
          values: rows.map((row) => row.value),
          unit,
          bands: query?.bands,
          range: query?.range,
          theme: palette.theme,
        })
      : null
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
        ? { areaColor: "transparent", borderColor: palette.theme.landBorder, borderWidth: 0.5 }
        : outline,
    }
    series = [layer]
    if (scale) extra = { visualMap: scale.visualMap }
    extra.tooltip = itemTooltip(
      (p) => `${tooltipName(p.name)} ${formatValue(numberAt(p, 0), unit)}`,
      palette.theme,
    )
  } else if (data.geometry === "point") {
    const located = features.flatMap((feature) => {
      return pointsOf(feature).map((at) => ({ feature, at }))
    })
    const values = located.map(({ feature }) => numberProp(feature, data.value) ?? 0)
    const largest = values.reduce((m, v) => Math.max(m, Math.abs(v)), 0)
    const byCategory = new Map<string, number[]>()
    located.forEach(({ feature }, i) => {
      const key = data.category ? String(feature.properties?.[data.category] ?? "") : TOTAL
      const indices = byCategory.get(key)
      if (indices) indices.push(i)
      else byCategory.set(key, [i])
    })
    const categories = data.category ? [...byCategory.keys()] : [TOTAL]
    const dense = located.length > DENSE_POINTS
    const size = (value: unknown): number => {
      const v = Array.isArray(value) ? Number(value[2]) : 0
      if (!data.value || !(largest > 0)) return POINT_PX
      return 2 * Math.max(POINT_MIN_RADIUS_PX, radiusFor(Math.abs(v), largest, PIE_MAX_RADIUS_PX))
    }
    const legendBlock = data.category
      ? houseLegend(
          categories,
          (c) => palette.nameFor(c, data.category!),
          options.width,
          palette.theme,
        )
      : undefined
    reserve = legendBlock?.height ?? 0
    const radius = values.reduce(
      (m, v) => Math.max(m, size([0, 0, v]) / 2),
      data.value && largest > 0 ? 0 : POINT_PX / 2,
    )
    pad = Math.ceil(radius + INK.mark)
    series = categories.map((category): ScatterSeriesOption => ({
      type: "scatter",
      name: category,
      coordinateSystem: "geo",
      z: Z_MARK,
      symbolSize: size,
      itemStyle: {
        color: palette.colorFor(category, data.category ?? TOTAL),
        ...(dense
          ? { borderColor: palette.theme.surface, borderWidth: DENSE_RIM_PX }
          : { borderColor: palette.theme.ink, borderWidth: INK.mark }),
      },
      emphasis: { disabled: true },
      data: (byCategory.get(category) ?? []).map((i) => {
        const { feature, at } = located[i]!
        return { name: nameOf(feature, i), value: [at[0], at[1], values[i]!] }
      }),
    }))
    extra.tooltip = itemTooltip((p) => {
      const value = data.value ? ` ${formatValue(numberAt(p, 2), unit)}` : ""
      return `${tooltipName(p.name)}${value}`
    }, palette.theme)
    if (legendBlock?.legend)
      extra.legend = {
        ...legendBlock.legend,
        backgroundColor: palette.theme.surface,
      }
  } else {
    const values = features.map((feature) => numberProp(feature, data.value))
    const width = lineWidths(values)
    const layer: LinesSeriesOption = {
      type: "lines",
      coordinateSystem: "geo",
      polyline: true,
      silent: false,
      emphasis: { disabled: true },
      lineStyle: { color: palette.colorFor(TOTAL, TOTAL), opacity: 0.9 },
      data: features.flatMap((feature, i) =>
        linesOf(feature).map((coords) => ({
          name: nameOf(feature, i),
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
    }, palette.theme)
  }

  const frame = frameMap(
    { bbox: data.bbox, context: data.context, key: data.key, ground: payload.ground },
    palette.theme,
    reserve,
  )
  const maps: NonNullable<Compiled["maps"]> = [
    ...(frame.maps ?? []),
    { key: data.key, geojson: featureCollection(features) },
  ]
  const option = applyTheme(
    {
      geo: geoComponent(data.bbox, frame.map, palette.theme, reserve, pad, frame.regions),
      ...(frame.graphic && { graphic: frame.graphic }),
      ...extra,
      // the scale colours the data layer only, never the ground series before it
      ...(extra.visualMap
        ? { visualMap: { ...(extra.visualMap as object), seriesIndex: frame.series.length } }
        : {}),
      series: [...frame.series, ...series],
    },
    palette.theme,
  )
  return {
    option,
    height: options.height ?? clampHeight(HEIGHT) + reserve,
    maps,
    basemap: frame.basemap,
  }
}
