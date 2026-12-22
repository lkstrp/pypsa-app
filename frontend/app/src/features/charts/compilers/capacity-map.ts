/** Pies on a map: one pie of capacity by carrier at every located bus, over the basemap its bounds pick. */
import type { PieSeriesOption } from "echarts"
import { clampHeight } from "./axes"
import { formatShare } from "@/lib/chart-style"
import { pieExtent } from "@/lib/chart-style"
import { encodeCapacityMap } from "@/lib/geo-core"
import { houseLegend } from "./legend"
import { frameMap, geoComponent, Z_MARK } from "./maps"
import { applyTheme } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

const HEIGHT = 480

export function compileCapacityMap(payload: PayloadOf<"geo">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { palette, width } = options
  const { style } = palette
  const { largest, radii, carriers, bbox: busBbox } = encodeCapacityMap(data.pies)
  if (!(largest > 0)) throw new Error("every bus has zero capacity; nothing to draw")
  const legend = houseLegend(
    carriers,
    (carrier) => palette.nameFor(carrier, "carrier"),
    width,
    palette.style,
  )
  const series = data.pies.map((pie, i): PieSeriesOption => ({
    type: "pie",
    name: pie.bus,
    coordinateSystem: "geo",
    center: [pie.lon, pie.lat],
    radius: radii[i]!,
    label: { show: false },
    labelLine: { show: false },
    emphasis: { scale: false },
    z: Z_MARK,
    data: pie.slices.map((slice) => ({
      name: slice.carrier,
      value: slice.value,
      itemStyle: {
        color: palette.colorFor(slice.carrier, "carrier"),
        borderColor: style.colors.ink,
        borderWidth: style.ink.mark,
      },
    })),
  }))
  const bbox = payload.ground?.bbox ?? busBbox
  const frame = frameMap(
    { bbox, extent: pieExtent(data.pies), ground: payload.ground },
    palette.style,
    legend.height,
  )
  const option = applyTheme(
    {
      // Backed by the surface so legend text never sits on land, whatever the geo box does.
      ...(legend.legend && {
        legend: {
          ...legend.legend,
          backgroundColor: palette.style.colors.surface,
        },
      }),
      tooltip: itemTooltip((p) => {
        const who = escapeHtml(`${p.seriesName ?? ""} · ${palette.nameFor(p.name, "carrier")}`)
        const share = p.percent == null ? "" : ` ${formatShare(p.percent)}`
        return `${who} ${formatValue(numberAt(p, 0), unit)}${share}`
      }, palette.style),
      geo: geoComponent(bbox, frame.map, palette.style, legend.height, 0, frame.regions),
      ...(frame.graphic && { graphic: frame.graphic }),
      series: [...frame.series, ...series],
    },
    palette.style,
  )
  const { maps, basemap } = frame
  return { option, height: options.height ?? clampHeight(HEIGHT) + legend.height, maps, basemap }
}
