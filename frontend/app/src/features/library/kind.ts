import { LayoutGrid } from "lucide-react"
import { projectSurfaceKind, type ProjectSurfaceDescriptor } from "@/features/project-surface"

/** The project overview (the library) as a surface: one per project, no id. */
export type LibraryDescriptor = ProjectSurfaceDescriptor<"library">

export const LIBRARY_KIND = projectSurfaceKind(
  "library",
  "Project",
  LayoutGrid,
  () => import("./LibraryPanel").then((m) => m.LibraryPanel),
  { groupWidth: 300 },
)
