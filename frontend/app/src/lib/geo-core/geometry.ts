/** A vector file's features: names, values, categories, coordinates and the sizes that follow from them. */
import {
  POINT_MIN_RADIUS_PX,
  nameOf,
  numberProp,
  radiusFor,
  visibleUnit,
  type Feature,
  type GeoScaleSpec,
  type GeometryPayload,
} from "@/lib/chart-style"

/** The category of a point or line file with no category column. */
export const TOTAL = "total"

export type Pt = [number, number]

export interface GeometryEncoding {
  unit: string | undefined
  /** The features, each with a `name` property every one of them can be matched by. */
  features: Feature[]
  names: string[]
  /** Per feature: the value column's number, null where it has none. */
  values: (number | null)[]
  /** The colour scale's input for a choropleth with a value column, else null. */
  scale: Pick<GeoScaleSpec, "values" | "unit" | "bands" | "range"> | null
}

export function encodeGeometry(
  payload: GeometryPayload,
  query: { bands?: GeoScaleSpec["bands"]; range?: GeoScaleSpec["range"] } | null | undefined,
): GeometryEncoding {
  const { data } = payload
  const unit = visibleUnit(payload.unit)
  const names = (data.features as Feature[]).map((feature, i) => nameOf(feature, i))
  const features = (data.features as Feature[]).map((feature, i) => ({
    ...feature,
    properties: { ...feature.properties, name: names[i] },
  }))
  const values = features.map((feature) => numberProp(feature, data.value))
  const scale =
    data.geometry === "polygon" && data.value
      ? {
          values: values.filter((v): v is number => v !== null),
          unit,
          bands: query?.bands,
          range: query?.range,
        }
      : null
  return { unit, features, names, values, scale }
}

/** A feature's category, the total for a file with no category column. */
export const categoryKey = (feature: Feature, category: string | null | undefined): string =>
  category ? String(feature.properties?.[category] ?? "") : TOTAL

/** The categories of `features` in first-seen order, the total alone without a category column. */
export const categoriesOf = (features: Feature[], category: string | null | undefined): string[] =>
  category ? [...new Set(features.map((feature) => categoryKey(feature, category)))] : [TOTAL]

const isPt = (c: unknown): c is Pt =>
  Array.isArray(c) && typeof c[0] === "number" && typeof c[1] === "number"

/** One point per Point, one per part of a MultiPoint. */
export function pointsOf(feature: Feature): Pt[] {
  const c = feature.geometry?.coordinates
  if (feature.geometry?.type === "MultiPoint") {
    return Array.isArray(c) ? c.filter(isPt).map(([x, y]): Pt => [x, y]) : []
  }
  return isPt(c) ? [[c[0], c[1]]] : []
}

/** One polyline per LineString, one per part of a MultiLineString. */
export function linesOf(feature: Feature): Pt[][] {
  const c = feature.geometry?.coordinates
  if (!Array.isArray(c)) return []
  return (feature.geometry?.type === "MultiLineString" ? c : [c]) as Pt[][]
}

export interface PointSizing {
  /** A point's radius in px: area-true against the largest, never under the floor; the fallback when nothing sizes. */
  radiusOf(value: number | null): number
  /** The largest radius any of the points gets. */
  maxRadiusPx: number
}

/** The point radii for `values`, sized by magnitude only with a value column that has a nonzero magnitude. */
export function pointSizing(
  values: (number | null)[],
  options: { hasValue: boolean; maxRadiusPx: number; fallbackRadiusPx: number },
): PointSizing {
  const { hasValue, maxRadiusPx, fallbackRadiusPx } = options
  const largest = values.reduce<number>((m, v) => Math.max(m, Math.abs(v ?? 0)), 0)
  if (!hasValue || !(largest > 0))
    return { radiusOf: () => fallbackRadiusPx, maxRadiusPx: fallbackRadiusPx }
  const radiusOf = (value: number | null) =>
    Math.max(POINT_MIN_RADIUS_PX, radiusFor(Math.abs(value ?? 0), largest, maxRadiusPx))
  return { radiusOf, maxRadiusPx: values.reduce<number>((m, v) => Math.max(m, radiusOf(v)), 0) }
}
