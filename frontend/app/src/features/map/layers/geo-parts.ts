/** Pieces the grid, geometry and capacity-map layer types share. */
import { z } from "zod"
import type { Scene } from "@/components/map"
import type { GeoScale } from "@/lib/chart-style"
import { formatQuantity, quantityParts } from "@/lib/chart-style"
import type { HoverValue, LayerLegend } from "./presentation"

/** `resolve` run once per distinct key, a null result included. */
export function oncePerKey<T>(resolve: (key: string) => T): (key: string) => T {
  const seen = new Map<string, T>()
  return (key) => {
    let value = seen.get(key)
    if (value === undefined) seen.set(key, (value = resolve(key)))
    return value
  }
}

export const hoverValue = (value: number | null, unit: string | null | undefined): HoverValue =>
  value === null ? { number: "–", unit: "" } : quantityParts(value, unit)

export const emptyScene = (): Scene => ({
  points: [],
  lines: [],
  rasters: [],
  shapes: [],
  hidden: new Set(),
})

export const legendScale = (scale: GeoScale, unit: string | undefined): LayerLegend["scale"] =>
  scale.legend.kind === "bands"
    ? { kind: "bands", pieces: scale.legend.pieces }
    : {
        kind: "ramp",
        gradient: scale.legend.gradient,
        low: formatQuantity(scale.legend.low, unit),
        high: formatQuantity(scale.legend.high, unit),
      }

/** A bbox [west, south, east, north] or a file's extent. */
export const geoWindow = z.union([
  z.tuple([z.number(), z.number(), z.number(), z.number()]),
  z.strictObject({
    file: z.string(),
    property: z.string().nullish(),
    values: z.array(z.string()).nullish(),
  }),
])
