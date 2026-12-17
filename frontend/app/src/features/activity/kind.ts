import { Activity } from "lucide-react"
import { projectSurfaceKind, type ProjectSurfaceDescriptor } from "@/features/project-surface"

/** The project's run activity as a surface: one per project, no id. */
export type ActivityDescriptor = ProjectSurfaceDescriptor<"activity">

export const ACTIVITY_KIND = projectSurfaceKind("activity", "Activity", Activity, () =>
  import("./ActivityPanel").then((m) => m.ActivityPanel),
)
