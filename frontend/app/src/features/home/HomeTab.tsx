import { useProjectId } from "@/workspace"
import { HomeSurface } from "./HomeSurface"

/** Home as a tab of the current project. */
export default function HomeTab() {
  const projectId = useProjectId()
  return projectId ? <HomeSurface projectId={projectId} /> : null
}
