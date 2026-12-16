import { House } from "lucide-react"
import { projectSurfaceKind, type ProjectSurfaceDescriptor } from "@/features/project-surface"

/** The project's home as a surface: one per project, no id. */
export type HomeDescriptor = ProjectSurfaceDescriptor<"home">

export const HOME_KIND = projectSurfaceKind("home", "Home", House, () =>
  import("./HomeSurface").then((m) => m.HomeSurface),
)
