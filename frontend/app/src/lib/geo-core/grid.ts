/** A gridded file's cells, their edges, classes and the colour scale's input. */
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import {
  categoryColors,
  cellStep,
  visibleUnit,
  type Colormap,
  type GeoScaleSpec,
  type GridPayload,
} from "@/lib/chart-style"

export interface GridEncoding {
  unit: string | undefined
  /** The cells with a finite value: lon, lat, value. */
  cells: [number, number, number][]
  /** The step between neighbouring cells; negative when the axis descends. */
  dx: number
  dy: number
  halfX: number
  halfY: number
  /** The cell edges, which can reach past the payload's bbox. */
  edges: { west: number; south: number; east: number; north: number }
  /** The classes of a classed grid with their colours, else null. */
  classes: { label: string; color: string }[] | null
  /** The colour scale's input; null for a classed grid, which has none. */
  scale: GeoScaleSpec | null
}

export function encodeGrid(
  payload: GridPayload,
  options: {
    query: { bands?: GeoScaleSpec["bands"]; range?: GeoScaleSpec["range"] } | null | undefined
    colormap: Colormap | null | undefined
    theme: Pick<ChartTheme, "categorical">
  },
): GridEncoding {
  const { data } = payload
  const unit = visibleUnit(payload.unit)
  const cells: [number, number, number][] = []
  data.values.forEach((row, j) =>
    row.forEach((value, i) => {
      if (value !== null && Number.isFinite(value)) cells.push([data.x[i]!, data.y[j]!, value])
    }),
  )
  const [west, south, east, north] = data.bbox
  const dx = cellStep(data.x, east - west)
  const dy = cellStep(data.y, north - south)
  const halfX = Math.abs(dx) / 2
  const halfY = Math.abs(dy) / 2
  const categories = data.categories ?? null
  const colors = categories ? categoryColors(categories, options.theme) : []
  return {
    unit,
    cells,
    dx,
    dy,
    halfX,
    halfY,
    edges: {
      west: Math.min(...data.x) - halfX,
      east: Math.max(...data.x) + halfX,
      south: Math.min(...data.y) - halfY,
      north: Math.max(...data.y) + halfY,
    },
    classes: categories ? categories.map((c, i) => ({ label: c.label, color: colors[i]! })) : null,
    scale: categories
      ? null
      : {
          values: cells.map((cell) => cell[2]),
          unit,
          bands: options.query?.bands,
          range: options.query?.range,
          colormap: options.colormap,
        },
  }
}
