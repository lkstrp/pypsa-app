import { z } from "zod"

export type LayerSource =
  | { kind: "file"; path: string; hash?: string }
  | { kind: "network"; path: string; hash?: string }

export const fileSource = z.strictObject({
  kind: z.literal("file"),
  path: z.string(),
  hash: z.string().optional(),
})

export const networkSource = z.strictObject({
  kind: z.literal("network"),
  path: z.string(),
  hash: z.string().optional(),
})

export const anySource = z.union([fileSource, networkSource])

/** Pickable file extensions, as the backend's grid and geometry sources accept them. */
export const GRID_EXTENSIONS = [".tif", ".tiff", ".nc", ".nc4", ".netcdf"]
export const GEOMETRY_EXTENSIONS = [".geojson", ".json"]

export const hasExtension = (path: string, extensions: readonly string[]): boolean => {
  const lower = path.toLowerCase()
  return extensions.some((ext) => lower.endsWith(ext))
}
