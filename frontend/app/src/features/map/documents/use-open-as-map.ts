import { useQueryClient } from "@tanstack/react-query"
import { createDocument, showApiError, useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { openTab, useProjectId } from "@/workspace"
import { specOfSeed, type MapDocumentSeed } from "./seed"

/**
 * Creates a map document from a seed, opens its map tab and lists it under Maps. Null for a
 * viewer of the project, who cannot create maps, which hides "Open as map".
 */
export function useOpenAsMap(): ((seed: MapDocumentSeed) => void) | null {
  const projectId = useProjectId()
  const queryClient = useQueryClient()
  const { data: project } = useProject(projectId, { throwOnError: false })
  if (!projectId || !project || !canEdit(project.effective_role)) return null
  return (seed) => {
    createDocument(queryClient, projectId, {
      kind: "map",
      name: seed.name,
      body: specOfSeed(seed),
    })
      .then((map) => openTab({ kind: "map", projectId, mapId: map.id }))
      .catch(showApiError)
  }
}
