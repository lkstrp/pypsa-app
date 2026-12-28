/** The capacity-map layer type: one network's capacity as a pie per bus. */
import { z } from "zod"
import type { ScenePoint } from "@/components/map"
import { formatLonLat, visibleUnit, type GeoPayload, type Rgb } from "@/lib/chart-style"
import { encodeCapacityMap } from "@/lib/geo-core"
import { chartPalette, type ChartPalette } from "@/lib/chart-style"
import { parseColor } from "@/lib/registry/colour"
import { layerLoad } from "./chart-query"
import { CapacityMapControls } from "./controls/CapacityMapControls"
import type { BuiltLayer, LayerType } from "./contract"
import { emptyScene, hoverValue, oncePerKey } from "./geo-parts"
import type { LegendItem } from "./presentation"
import { networkSource } from "./source"

export const capacityMapQuery = z.strictObject({
  bus_carrier: z.string().nullish(),
  carrier: z.array(z.string()).nullish(),
  metric: z.enum(["optimal_capacity", "installed_capacity"]).default("optimal_capacity"),
})

export const capacityMapParams = z.strictObject({
  form: z.literal("capacity_map").default("capacity_map"),
  query: capacityMapQuery.default(() => ({ metric: "optimal_capacity" as const })),
  style: z.record(z.string(), z.unknown()).nullish(),
  echarts: z.record(z.string(), z.unknown()).nullish(),
})
export type CapacityMapParams = z.output<typeof capacityMapParams>

function buildCapacityMap(payload: GeoPayload, palette: ChartPalette): BuiltLayer {
  const { data } = payload
  const unit = visibleUnit(payload.unit)
  const { totals, radii, carriers, bbox } = encodeCapacityMap(data.pies)
  const rgb = (color: string): Rgb => parseColor(color) ?? palette.style.map.outline
  const surface = rgb(palette.style.colors.surface)
  const carrierRgb = oncePerKey((carrier) => rgb(palette.colorFor(carrier, "carrier")))
  const item = (carrier: string): LegendItem => ({
    color: palette.colorFor(carrier, "carrier"),
    label: palette.nameFor(carrier, "carrier"),
  })
  const points: ScenePoint[] = data.pies.map((pie, i) => ({
    id: pie.bus,
    position: [pie.lon, pie.lat],
    radiusPx: radii[i]!,
    fill: surface,
    wedges: pie.slices.map((slice) => ({
      value: slice.value,
      color: carrierRgb(slice.carrier),
    })),
    alpha: 1,
    ring: false,
  }))
  const [west, south, east, north] = bbox
  return {
    scene: { ...emptyScene(), points },
    bounds: { west, south, east, north },
    legend: {
      name: "Capacity",
      unit,
      scale: { kind: "categories", items: carriers.map(item) },
      hint: null,
    },
    defaultOpacity: 1,
    hover(pick) {
      if (pick.kind !== "point") return null
      const i = data.pies.findIndex((pie) => pie.bus === pick.id)
      const pie = data.pies[i]
      if (!pie) return null
      return {
        kind: "pie",
        name: pie.bus,
        where: formatLonLat(pie.lon, pie.lat),
        total: hoverValue(totals[i]!, unit),
        slices: pie.slices.map((slice) => ({
          item: item(slice.carrier),
          value: hoverValue(slice.value, unit),
        })),
      }
    },
  }
}

export const capacityMapType: LayerType<CapacityMapParams, GeoPayload> = {
  id: "capacity_map",
  label: "Capacity map",
  source: networkSource,
  params: capacityMapParams,
  Controls: CapacityMapControls,
  accepts: (source) => source.kind === "network",
  load: (source, params, ctx) =>
    layerLoad<GeoPayload>({ type: "capacity_map", source, params }, ctx),
  build(payload, _params, ctx) {
    if (payload.data.kind !== "geo")
      throw new Error(`capacity map layer got a ${payload.data.kind} payload`)
    return buildCapacityMap(payload, chartPalette(payload, ctx.isDark))
  },
}
