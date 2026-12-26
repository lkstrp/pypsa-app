/** What kind of file a project path is, and how that kind reads. */
import {
  File as FileIcon,
  FileCode,
  FileText,
  Globe,
  Image,
  Map as MapIcon,
  Network,
  Table2,
  type LucideIcon,
} from "lucide-react"

export type FileKind =
  | "network"
  | "grid"
  | "geometry"
  | "table"
  | "figure"
  | "log"
  | "text"
  | "other"

export const dirName = (path: string) => path.split("/").slice(0, -1).join("/")
export const baseName = (path: string) => path.split("/").at(-1) ?? path

const GEOMETRY_DIRS = new Set(["shapes", "geo"])

export const extensionOf = (path: string) => {
  const name = baseName(path).toLowerCase()
  return name.includes(".") ? name.slice(name.lastIndexOf(".") + 1) : ""
}

export function fileKind(path: string, networkPaths: ReadonlySet<string>): FileKind {
  if (networkPaths.has(path)) return "network"
  const parts = path.toLowerCase().split("/")
  const ext = extensionOf(path)
  const underGeo = parts.slice(0, -1).some((p) => GEOMETRY_DIRS.has(p))
  if (ext === "geojson") return "geometry"
  if (underGeo && ["gpkg", "shp", "parquet"].includes(ext)) return "geometry"
  if (["nc", "nc4", "netcdf", "zarr", "tif", "tiff"].includes(ext)) return "grid"
  if (["csv", "parquet", "xlsx"].includes(ext)) return "table"
  if (["png", "jpg", "jpeg", "gif", "webp", "svg", "pdf", "html"].includes(ext)) return "figure"
  if (ext === "log") return "log"
  if (["yaml", "yml", "txt", "md", "json", "toml"].includes(ext)) return "text"
  return "other"
}

export const KIND_LABEL: Record<FileKind, string> = {
  network: "Network",
  grid: "Grid",
  geometry: "Geometry",
  table: "Table",
  figure: "Figure",
  log: "Log",
  text: "Text",
  other: "File",
}

export const KIND_ICON: Record<FileKind, LucideIcon> = {
  network: Network,
  grid: Globe,
  geometry: MapIcon,
  table: Table2,
  figure: Image,
  log: FileText,
  text: FileCode,
  other: FileIcon,
}
