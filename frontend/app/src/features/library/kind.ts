import { Library } from "lucide-react"
import { projectSurfaceKind, type ProjectSurfaceDescriptor } from "@/features/project-surface"

/** The project's library as a surface: one per project, no id. */
export type LibraryDescriptor = ProjectSurfaceDescriptor<"library">

export const LIBRARY_KIND = projectSurfaceKind("library", "Library", Library, () =>
  import("./LibraryPanel").then((m) => m.LibraryPanel),
)
