/** The geometry layer type: a vector input file as choropleth polygons, points or lines. */
import { z } from "zod"
import type { Bounds, GeoJsonGeometry, SceneShape } from "@/components/map"
import { geoScale, lineWidths, type Feature, type GeometryPayload } from "@/lib/chart-style"
import { TOTAL, categoriesOf, categoryKey, encodeGeometry, pointSizing } from "@/lib/geo-core"
import { chartPalette, type ChartPalette } from "@/lib/chart-style"
import { parseColor } from "@/lib/registry/colour"
import { layerLoad } from "./chart-query"
import { GeometryControls } from "./controls/GeometryControls"
import { GEOMETRY_EXTENSIONS, hasExtension } from "./source"
import type { BuiltLayer, LayerType } from "./contract"
import { emptyScene, geoWindow, hoverValue, legendScale, oncePerKey } from "./geo-parts"
import type { LayerLegend, LegendItem } from "./presentation"
import { fileSource } from "./source"

const POINT_RADIUS_PX = 4

const filters = z.record(
  z.string(),
  z.union([z.string(), z.number(), z.array(z.union([z.string(), z.number()]))]),
)

export const geometryQuery = z.strictObject({
  bands: z.union([z.number(), z.array(z.number()).max(13)]).nullish(),
  category: z.string().nullish(),
  credit: z.string().nullish(),
  filters: filters.optional(),
  join: z
    .strictObject({
      aggregate: z.enum(["sum", "mean", "first"]),
      file: z.string(),
      filters: filters.optional(),
      key: z.string().nullish(),
      on: z.string(),
      value: z.string(),
    })
    .nullish(),
  lat: z.string().nullish(),
  lon: z.string().nullish(),
  measure: z.literal("area").nullish(),
  range: z.tuple([z.number(), z.number()]).nullish(),
  title: z.string().nullish(),
  unit: z.string().nullish(),
  value: z.string().nullish(),
  window: geoWindow.nullish(),
  wkt: z.string().nullish(),
})

const FORMS = ["choropleth", "points", "lines"] as const

export const geometryParams = z.strictObject({
  form: z.enum(FORMS).default("choropleth"),
  query: geometryQuery.default(() => ({})),
  style: z.record(z.string(), z.unknown()).nullish(),
  echarts: z.record(z.string(), z.unknown()).nullish(),
})
export type GeometryParams = z.output<typeof geometryParams>

function buildGeometry(
  payload: GeometryPayload,
  query: GeometryParams["query"],
  palette: ChartPalette,
): BuiltLayer {
  const { data } = payload
  const { unit, features, names, values, scale: scaleSpec } = encodeGeometry(payload, query)
  const [west, south, east, north] = data.bbox
  const bounds: Bounds = { west, south, east, north }
  const dimension = data.category ?? TOTAL
  const categoryOf = (feature: Feature): string | null =>
    data.category ? categoryKey(feature, data.category) : null
  const item = (category: string): LegendItem => ({
    color: palette.colorFor(category, dimension),
    label: palette.nameFor(category, dimension),
  })

  let shapeOf: (
    feature: Feature,
    value: number | null,
  ) => Omit<SceneShape, "id" | "geometry" | "alpha">
  let legendItems: LayerLegend["scale"] = null
  let hint: string | null = null
  let defaultOpacity = 1

  if (data.geometry === "polygon") {
    defaultOpacity = palette.style.map.polygonOpacity
    if (scaleSpec) {
      const scale = geoScale(scaleSpec)
      const colorOf = scale.colorOf
      const fillOf = (value: number | null) => {
        const color = value === null ? null : colorOf(value)
        return color === null ? null : parseColor(color)
      }
      legendItems = legendScale(scale, unit)
      const border = parseColor(palette.style.colors.landBorder)
      shapeOf = (_, value) => ({
        fill: fillOf(value),
        stroke: border,
        widthPx: palette.style.map.choroplethBorderPx,
        radiusPx: 0,
      })
    } else {
      const ink = parseColor(palette.style.colors.ink)
      shapeOf = () => ({
        fill: null,
        stroke: ink,
        widthPx: palette.style.map.strokePx,
        radiusPx: 0,
      })
    }
  } else if (data.geometry === "point") {
    const sizing = pointSizing(values, {
      hasValue: Boolean(data.value),
      maxRadiusPx: palette.style.map.pointMaxRadiusPx,
      fallbackRadiusPx: POINT_RADIUS_PX,
    })
    if (data.category) {
      legendItems = { kind: "categories", items: categoriesOf(features, data.category).map(item) }
    }
    const fillOf = oncePerKey((category) => parseColor(palette.colorFor(category, dimension)))
    shapeOf = (feature, value) => ({
      fill: fillOf(categoryOf(feature) ?? TOTAL),
      stroke: palette.style.map.outline,
      widthPx: 1,
      radiusPx: sizing.radiusOf(value),
    })
  } else {
    const width = lineWidths(values)
    const stroke = parseColor(palette.colorFor(TOTAL, TOTAL))
    if (data.value) hint = "width by value"
    shapeOf = (_, value) => ({
      fill: null,
      stroke,
      widthPx: width(value),
      radiusPx: 0,
    })
  }

  const shapes: SceneShape[] = features.flatMap((feature, i) =>
    feature.geometry
      ? [
          {
            id: String(i),
            geometry: feature.geometry as GeoJsonGeometry,
            alpha: defaultOpacity,
            ...shapeOf(feature, values[i] ?? null),
          },
        ]
      : [],
  )
  return {
    scene: { ...emptyScene(), shapes },
    bounds,
    legend: { name: data.name, unit, scale: legendItems, hint },
    defaultOpacity,
    hover(pick) {
      if (pick.kind !== "shape") return null
      const i = Number(pick.id)
      const feature = features[i]
      if (!feature) return null
      const category = categoryOf(feature)
      const value = values[i] ?? null
      return {
        kind: "feature",
        name: names[i]!,
        category: category === null ? null : item(category),
        value: data.value ? hoverValue(value, unit) : null,
      }
    },
  }
}

export const geometryType: LayerType<GeometryParams, GeometryPayload> = {
  id: "geometry",
  label: "Geometry",
  source: fileSource,
  params: geometryParams,
  Controls: GeometryControls,
  accepts: (source) => source.kind === "file" && hasExtension(source.path, GEOMETRY_EXTENSIONS),
  // The backend refuses a form that does not match the file's geometry (points as choropleth).
  async initialParams(draws) {
    for (const form of FORMS) {
      const params = geometryParams.parse({ form })
      if (await draws(params)) return params
    }
    return geometryParams.parse({})
  },
  load: (source, params, ctx) =>
    layerLoad<GeometryPayload>({ type: "geometry", source, params }, ctx),
  build(payload, params, ctx) {
    if (payload.data.kind !== "geometry")
      throw new Error(`geometry layer got a ${payload.data.kind} payload`)
    return buildGeometry(payload, params.query, chartPalette(payload, ctx.isDark))
  },
}
