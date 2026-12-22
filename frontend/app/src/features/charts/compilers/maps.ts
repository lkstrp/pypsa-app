/** What the map compilers share: the frame under the data, the geo component and the value scale. */
import type {
  ContinuousVisualMapComponentOption,
  GeoComponentOption,
  GraphicComponentOption,
  LinesSeriesOption,
  PiecewiseVisualMapComponentOption,
  ScatterSeriesOption,
  SeriesOption,
} from "echarts"
import type { GeoJson } from "@/components/map"
import type { Schemas } from "@/lib/api/types"
import { formatQuantity, type ChartStyle, type Colormap } from "@/lib/chart-style"
import { geoScale, type Bbox, type BandPiece, type ScaleLegend } from "@/lib/chart-style"
import { quantityLabel } from "./labels"
import { landStyle, textStyle } from "./theme"
import type { Compiled } from "./types"

const INSET = 8
/** Room under the plot for the value scale. */
const SCALE_PX = 40
const BAR_PX = 140
const BAR_GAP_PX = 10
const PIECE_PX = 10
const PIECE_GAP_PX = 6
/** The extent of the `europe_countries` basemap as west, south, east, north. */
const EUROPE: readonly number[] = [-25, 33, 45, 72]
const EMPTY = "empty"

const inEurope = ([west, south, east, north]: Bbox): boolean =>
  west >= EUROPE[0]! && south >= EUROPE[1]! && east <= EUROPE[2]! && north <= EUROPE[3]!

/** A short stable hash, so equal context features share one registered map. */
function hash(text: string): string {
  let h = 5381
  for (let i = 0; i < text.length; i++) h = ((h << 5) + h + text.charCodeAt(i)) | 0
  return (h >>> 0).toString(36)
}

export function featureCollection(features: unknown[]): GeoJson {
  return { type: "FeatureCollection", features } as unknown as GeoJson
}

type MapContext = Schemas["MapContext"]
type LineRole = keyof MapContext["lines"]

/** Draw order of the context, bottom to top: the land box, then these areas. */
const AREAS = ["forest", "builtUp", "water"] as const
const LAND = "land"
/** Above the context and its lines, the data; above the data, the coast, borders and towns. */
const Z_LINE = 1
const Z_OVER = 3
const Z_PLACE = 4
/** Data drawn as marks (pies, points) sits over the towns: it is the map's story. */
export const Z_MARK = 5
const BORDERS: ReadonlySet<LineRole> = new Set(["stateBorder", "countryBorder"])
/** A region's borders are its story, a continent's a hairline between many. */
const borderWeight = (zoom: number): number => (zoom >= 9 ? 1.6 : zoom >= 7 ? 1.2 : 0.9)
/** Per tier (capital, major city, city, town): dot size, label size and weight, opacity. */
const placeTiers = (style: ChartStyle): readonly [number, number, number, number][] => [
  [6, 12, 700, 1],
  [5, style.font.text, 600, 1],
  [3.6, style.font.amount, style.font.emphasis, 0.9],
  [2.6, style.font.credit, style.font.regular, 0.72],
]
const CREDIT_INSET = 4

/** What a map stands on: the registered frame, its region styles and the context series. */
export interface Frame {
  map: string
  maps: Compiled["maps"]
  basemap?: string
  regions?: GeoComponentOption["regions"]
  /** The context's lines and town labels, to draw with the data series. */
  series: SeriesOption[]
  graphic?: GraphicComponentOption[]
}

/**
 * The map under the data. With a `ground` (OpenStreetMap context from the server): land, water and land cover,
 * roads, rail, coast, borders, towns and the credit. Else the context features, else Europe when the data lies in
 * it, else nothing. `extent` is the unpadded data box the Europe test runs on, the bbox when absent; `bottom` is
 * the room under the plot the credit stays clear of.
 */
export function frameMap(
  frame: {
    bbox: Bbox
    extent?: Bbox
    context?: unknown[] | null
    key?: string
    ground?: MapContext | null
  },
  style: ChartStyle,
  bottom = 0,
): Frame {
  if (frame.ground) return groundFrame(frame, frame.ground, style, bottom)
  if (frame.context && frame.context.length > 0) {
    const key = `ctx-${frame.key ?? hash(JSON.stringify(frame.context))}`
    return { map: key, maps: [{ key, geojson: featureCollection(frame.context) }], series: [] }
  }
  if (inEurope(frame.extent ?? frame.bbox))
    return { map: "europe_countries", maps: undefined, basemap: "europe_countries", series: [] }
  return { map: EMPTY, maps: [{ key: EMPTY, geojson: featureCollection([]) }], series: [] }
}

function feature(name: string, geometry: unknown) {
  return { type: "Feature", properties: { name }, geometry }
}

function groundFrame(
  frame: { bbox: Bbox; context?: unknown[] | null; key?: string },
  ground: MapContext,
  style: ChartStyle,
  bottom: number,
): Frame {
  const [west, south, east, north] = frame.bbox
  const box = {
    type: "Polygon",
    coordinates: [
      [
        [west, south],
        [east, south],
        [east, north],
        [west, north],
        [west, south],
      ],
    ],
  }
  const tiers = placeTiers(style)
  const areas = AREAS.filter((role) => ground.areas[role])
  const outlines = (frame.context ?? []).map((f, i) => ({
    ...(f as object),
    properties: { name: `context:${i}` },
  }))
  const features = [
    feature(LAND, box),
    ...areas.map((role) => feature(role, ground.areas[role])),
    ...outlines,
  ]
  // by the window, not `frame.key`: one feature set can sit in two windows with two grounds
  const key = `osm-${hash(JSON.stringify([frame.bbox, ground.bbox, ground.zoom]))}`
  const flat = (areaColor: string) => ({ areaColor, borderWidth: style.marks.osm.flatBorder })
  const regions: GeoComponentOption["regions"] = [
    { name: LAND, itemStyle: flat(style.colors.land) },
    ...areas.map((role) => ({ name: role, itemStyle: flat(style.colors.map[role]) })),
    ...outlines.map((_, i) => ({
      name: `context:${i}`,
      itemStyle: {
        areaColor: style.colors.none,
        borderColor: style.colors.landBorder,
        borderWidth: style.marks.osm.landBorder,
      },
    })),
  ]
  const silent = { silent: true, tooltip: { show: false }, legendHoverLink: false } as const
  const weight = borderWeight(ground.zoom)
  const series: SeriesOption[] = style.marks.osm.lines.flatMap(
    ({ role, token, width, casing, dash, over }) => {
      const coords = ground.lines[role]
      if (!coords || coords.length === 0) return []
      const scaled = BORDERS.has(role) ? width * weight : width
      const line = (color: string, w: number, opacity = 1): LinesSeriesOption => ({
        type: "lines",
        name: role,
        coordinateSystem: "geo",
        polyline: true,
        lineStyle: {
          color,
          width: Math.round(w * 100) / 100,
          opacity,
          ...(dash && { type: dash }),
        },
        data: coords.map((c) => ({ coords: c })),
        z: over ? Z_OVER : Z_LINE,
        ...silent,
      })
      return casing
        ? [
            line(style.colors.surface, casing, style.marks.osm.casingOpacity),
            line(style.colors.map[token], scaled),
          ]
        : [line(style.colors.map[token], scaled)]
    },
  )
  if (ground.places.length > 0) {
    const places: ScatterSeriesOption = {
      type: "scatter",
      name: "place",
      coordinateSystem: "geo",
      itemStyle: {
        color: style.colors.map.place,
        borderColor: style.colors.surface,
        borderWidth: style.marks.osm.border,
      },
      label: {
        show: true,
        position: "right",
        distance: 4,
        color: style.colors.map.place,
        textBorderColor: style.colors.surface,
        textBorderWidth: style.marks.osm.textBorder,
        formatter: "{b}",
      },
      labelLayout: { hideOverlap: true },
      // The weightiest first: overlap hiding keeps the capital over the town.
      data: [...ground.places]
        .sort((a, b) => a.tier - b.tier)
        .map((p) => {
          const [size, font, weight, opacity] = tiers[p.tier] ?? tiers[3]!
          return {
            name: p.name,
            value: [p.lon, p.lat],
            symbolSize: size,
            itemStyle: { opacity },
            label: { fontSize: font, fontWeight: weight, opacity },
          }
        }),
      z: Z_PLACE,
      ...silent,
    }
    series.push(places)
  }
  const graphic: GraphicComponentOption[] = [
    {
      type: "text",
      id: "credit",
      right: INSET + CREDIT_INSET,
      bottom: INSET + bottom + CREDIT_INSET,
      silent: true,
      z: 100,
      style: {
        text: ground.credit,
        fill: style.colors.ink,
        opacity: style.marks.osm.creditOpacity,
        fontSize: style.font.credit,
        fontFamily: style.font.family,
      },
    },
  ]
  return {
    map: key,
    maps: [{ key, geojson: featureCollection(features) }],
    regions,
    series,
    graphic,
  }
}

/** `boundingCoords` of a bbox: top-left and bottom-right as lon, lat. */
export const boundingCoords = ([west, south, east, north]: Bbox): number[][] => [
  [west, north],
  [east, south],
]

/** The box every layer of the chart shares, so the frame and the data series line up. */
export function layoutBox(bottom: number, pad = 0) {
  const edge = INSET + pad
  return { left: edge, right: edge, top: edge, bottom: edge + bottom }
}

export function geoComponent(
  bbox: Bbox,
  map: string,
  style: ChartStyle,
  bottom: number,
  /** Px of room on every side, for symbols and strokes that reach past their coordinates. */
  pad = 0,
  regions?: GeoComponentOption["regions"],
): GeoComponentOption {
  return {
    map,
    ...(regions && { regions }),
    roam: false,
    boundingCoords: boundingCoords(bbox),
    ...layoutBox(bottom, pad),
    emphasis: { disabled: true },
    select: { disabled: true },
    silent: true,
    itemStyle: landStyle(style),
  }
}

export interface ScaleSpec {
  values: number[]
  unit: string | null | undefined
  bands?: number | number[] | null
  range?: [number, number] | null
  /** Overrides the automatic ramp; null keeps it. */
  colormap?: Colormap | null
  style: ChartStyle
  /** The value dimension of the series the scale colours. */
  dimension?: number
}

export interface Scale {
  visualMap: ContinuousVisualMapComponentOption | PiecewiseVisualMapComponentOption
  /** The px the plot gives up under it. */
  reserve: number
  /** The colour the scale gives `value`, as the ECharts visual map would; null where it draws nothing (outside a set range). */
  colorOf(value: number): string | null
  legend: ScaleLegend
}

/** A vertical piecewise legend in the bottom-left corner, and the room under the plot it takes. */
export function pieceScale(
  pieces: PiecewiseVisualMapComponentOption["pieces"] & {},
  style: ChartStyle,
  dimension?: number,
): { visualMap: PiecewiseVisualMapComponentOption; reserve: number } {
  return {
    visualMap: {
      type: "piecewise",
      ...(dimension !== undefined && { dimension }),
      left: INSET,
      bottom: INSET,
      padding: 0,
      textStyle: textStyle(style, style.font.text, style.colors.muted),
      orient: "vertical",
      pieces,
      itemWidth: style.marks.osm.itemWidth,
      itemHeight: PIECE_PX,
      itemGap: PIECE_GAP_PX,
      itemSymbol: "rect",
    },
    reserve: pieces.length * (PIECE_PX + PIECE_GAP_PX) + INSET,
  }
}

export function valueScale(spec: ScaleSpec): Scale {
  const { style } = spec
  const scale = geoScale(spec)
  const { unit, low, high, colors, legend, colorOf } = scale
  if (scale.pieces) {
    return { ...pieceScale(scale.pieces as BandPiece[], style, spec.dimension), colorOf, legend }
  }
  const ends = [low, high].map((bound) => formatQuantity(bound, unit))
  return {
    visualMap: {
      type: "continuous",
      ...(spec.dimension !== undefined && { dimension: spec.dimension }),
      left: INSET,
      bottom: INSET,
      padding: 0,
      textStyle: textStyle(style, style.font.text, style.colors.muted),
      orient: "horizontal",
      min: low,
      max: high,
      calculable: false,
      itemHeight: BAR_PX,
      text: [ends[1]!, ends[0]!],
      textGap: BAR_GAP_PX,
      inRange: { color: colors },
      controller: { inRange: { color: colors } },
      formatter: quantityLabel(unit),
    },
    reserve: SCALE_PX,
    colorOf,
    legend,
  }
}
