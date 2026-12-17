/** The payloads a map can draw: a grid, a geometry or a capacity map, and the guard that tells them from the rest. */
import type { MapPayload } from "@/lib/geo-core"
import type { ChartPayload } from "./compilers/types"

export type { MapPayload }

export const isMapPayload = (p: ChartPayload): p is MapPayload =>
  p.data.kind === "grid" || p.data.kind === "geometry" || p.data.kind === "geo"
