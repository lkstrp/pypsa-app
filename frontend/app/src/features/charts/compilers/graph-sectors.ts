/** Draws the server's sector ellipses under the conversion graph's nodes and, on a dense graph, component labels from the style's label zoom. */
import type { ECharts, GraphicComponentOption } from "echarts"
import type { ChartStyle } from "@/lib/chart-style"
import type { SectorName } from "@/lib/registry/chart-tokens"
import { graphicGroup } from "./graphic-group"
import type { AfterRender } from "./types"

export const GRAPH_SECTORS_ID = "graph-sectors"
/** The id the compiler gives its graph series, so the hook can address it. */
export const GRAPH_SERIES_ID = "graph"
/** Above this many nodes the component labels hide at rest. */
export const DENSE_NODES = 60
const LABEL_GAP = 3

export interface Ellipse {
  cx: number
  cy: number
  rx: number
  ry: number
}

export interface GraphSectorsInput {
  sectors: (Ellipse & { name: SectorName })[]
  style: ChartStyle
  /** The non-bus nodes, whose labels a dense graph hides at rest. */
  componentNames: string[]
  dense: boolean
}

/** An ellipse in series coordinates as pixels: the centre mapped, each radius scaled by its axis. */
export function ellipsePixels(
  { cx, cy, rx, ry }: Ellipse,
  toPixel: (point: [number, number]) => number[],
): Ellipse {
  const [px, py] = toPixel([cx, cy])
  return {
    cx: px,
    cy: py,
    rx: Math.abs(toPixel([cx + rx, cy])[0] - px),
    ry: Math.abs(toPixel([cx, cy + ry])[1] - py),
  }
}

/** The point at 45 degrees up-left on the ellipse, pushed outward. */
export function labelAnchor({ cx, cy, rx, ry }: Ellipse): {
  x: number
  y: number
} {
  return {
    x: cx - rx * Math.SQRT1_2 - LABEL_GAP,
    y: cy - ry * Math.SQRT1_2 - LABEL_GAP,
  }
}

/** The graph series' roam zoom, 1 at rest. */
function roamZoom(chart: ECharts): number {
  const model = (
    chart as unknown as {
      getModel(): {
        getSeriesCount(): number
        getSeriesByIndex(i: number): {
          id?: string
          coordinateSystem: { getRoamTransform(): number[] }
        }
      }
    }
  ).getModel()
  for (let i = 0; i < model.getSeriesCount(); i++) {
    const series = model.getSeriesByIndex(i)
    if (series.id === GRAPH_SERIES_ID) return series.coordinateSystem.getRoamTransform()[0] ?? 1
  }
  throw new Error(`no series with id ${GRAPH_SERIES_ID}`)
}

type DataItem = { name?: string; label?: Record<string, unknown> } & Record<string, unknown>

function graphData(chart: ECharts): DataItem[] | undefined {
  const series = (chart.getOption() as { series?: { id?: string; data?: DataItem[] }[] }).series
  return series?.find((s) => s.id === GRAPH_SERIES_ID)?.data
}

export function graphSectorsHook({
  sectors,
  style,
  componentNames,
  dense,
}: GraphSectorsInput): AfterRender {
  const components = new Set(componentNames)

  return (chart) => {
    const group = graphicGroup(chart, GRAPH_SECTORS_ID)
    const draw = () => {
      if (sectors.length === 0) return
      const toPixel = (point: [number, number]) =>
        chart.convertToPixel({ seriesId: GRAPH_SERIES_ID }, point) as number[]
      group.draw((groupId) =>
        sectors.flatMap((sector, i): GraphicComponentOption[] => {
          const placed = ellipsePixels(sector, toPixel)
          const hue = style.colors.sectors[sector.name]
          const { x, y } = labelAnchor(placed)
          return [
            {
              type: "ellipse",
              id: `${groupId}-${i}`,
              silent: true,
              z: -1,
              shape: placed,
              style: {
                fill: hue,
                fillOpacity: style.marks.sectors.fill,
                stroke: hue,
                strokeOpacity: style.marks.sectors.stroke,
                lineWidth: style.marks.sectors.line,
              },
            },
            {
              type: "text",
              id: `${groupId}-${i}-label`,
              silent: true,
              z: -1,
              x,
              y,
              style: {
                text: sector.name,
                fill: style.colors.ink,
                stroke: style.colors.surface,
                lineWidth: style.marks.sectors.labelHalo,
                fontFamily: style.font.family,
                fontSize: style.font.text,
                fontWeight: style.font.emphasis,
                align: "right",
                verticalAlign: "bottom",
              },
            },
          ]
        }),
      )
    }

    let shown = false
    const syncLabels = () => {
      if (!dense) return
      const show = roamZoom(chart) >= style.marks.sectors.labelZoom
      if (show === shown) return
      const data = graphData(chart)
      if (!data) throw new Error(`no data on series ${GRAPH_SERIES_ID}`)
      shown = show
      chart.setOption({
        series: [
          {
            id: GRAPH_SERIES_ID,
            data: data.map((d) =>
              d.name !== undefined && components.has(d.name)
                ? { ...d, label: { ...d.label, show } }
                : d,
            ),
          },
        ],
      })
    }

    const onRoam = () => {
      syncLabels()
      draw()
    }
    draw()
    syncLabels()
    chart.on("graphRoam", onRoam)
    return () => {
      chart.off("graphRoam", onRoam)
      group.remove()
    }
  }
}
