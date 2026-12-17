import type { GeoPayload, GeometryPayload, GridPayload } from "@/lib/chart-style"

/** The payloads a map can draw: a grid, a geometry or a capacity map. */
export type MapPayload = GridPayload | GeometryPayload | GeoPayload
