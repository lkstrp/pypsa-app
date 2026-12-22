/** Gridded input files: one rectangle per cell on a map frame, coloured by value through the scale. */
import type { CustomSeriesOption, CustomSeriesRenderItem, VisualMapComponentOption } from "echarts"
import { formatLonLat } from "@/lib/chart-style"
import { encodeGrid } from "@/lib/geo-core"
import { clampHeight } from "./axes"
import { frameMap, geoComponent, pieceScale, valueScale } from "./maps"
import { applyTheme } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiler, GridData } from "./types"

const HEIGHT = 480

export const compileGrid: Compiler<"grid"> = (payload, options) => {
  const { data, definition } = payload
  const { palette } = options
  const query = definition.source === "grid" ? definition.query : null
  const {
    unit,
    cells,
    halfX,
    halfY,
    edges,
    classes,
    scale: scaleSpec,
  } = encodeGrid(payload, {
    query,
    colormap: definition.style?.colormap,
    theme: palette.style.colors,
  })
  const [west, south, east, north] = data.bbox
  // Fit the view to the cell edges: a raster's cells can reach past its window bbox.
  const fit: GridData = {
    ...data,
    bbox: [
      Math.min(west, edges.west),
      Math.min(south, edges.south),
      Math.max(east, edges.east),
      Math.max(north, edges.north),
    ],
  }
  const categories = data.categories ?? null
  const scale: { visualMap: VisualMapComponentOption; reserve: number } = classes
    ? pieceScale(
        classes.map(({ label, color }, i) => ({ value: i, label, color })),
        palette.style,
        2,
      )
    : valueScale({ ...scaleSpec!, style: palette.style, dimension: 2 })
  const renderItem: CustomSeriesRenderItem = (_params, api) => {
    const x = api.value(0) as number
    const y = api.value(1) as number
    const a = api.coord([x - halfX, y - halfY])
    const b = api.coord([x + halfX, y + halfY])
    return {
      type: "rect",
      shape: {
        x: Math.min(a[0]!, b[0]!),
        y: Math.min(a[1]!, b[1]!),
        width: Math.abs(b[0]! - a[0]!),
        height: Math.abs(b[1]! - a[1]!),
      },
      style: { fill: api.visual("color") as string },
    }
  }
  const frame = frameMap(
    { bbox: fit.bbox, extent: data.bbox, context: data.context, ground: payload.ground },
    palette.style,
    scale.reserve,
  )
  const series: CustomSeriesOption = {
    type: "custom",
    coordinateSystem: "geo",
    renderItem,
    data: cells,
    encode: { x: 0, y: 1, tooltip: 2 },
    dimensions: ["lon", "lat", "value"],
    silent: false,
  }
  const option = applyTheme(
    {
      geo: geoComponent(fit.bbox, frame.map, palette.style, scale.reserve, 0, frame.regions),
      ...(frame.graphic && { graphic: frame.graphic }),
      visualMap: { ...scale.visualMap, seriesIndex: frame.series.length },
      tooltip: itemTooltip((p) => {
        const [lon, lat] = Array.isArray(p.value) ? p.value : []
        const where = formatLonLat(Number(lon), Number(lat))
        if (categories) {
          const index = numberAt(p, 2)
          const category = index === null ? undefined : categories[index]
          if (!category) throw new Error(`class index ${index} has no category`)
          return `${escapeHtml(where)} ${escapeHtml(category.label)}`
        }
        return `${escapeHtml(where)} ${formatValue(numberAt(p, 2), unit)}`
      }, palette.style),
      series: [...frame.series, series],
    },
    palette.style,
  )
  return {
    option,
    height: options.height ?? clampHeight(HEIGHT) + scale.reserve,
    maps: frame.maps,
    basemap: frame.basemap,
  }
}
