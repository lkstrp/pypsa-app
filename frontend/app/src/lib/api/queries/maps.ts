/** The picker's map sources and the server render of a layer. */
import { queryOptions, useQuery } from "@tanstack/react-query"
import { api, unwrap, unwrapSchema } from "../client"
import type { LayerInstance } from "@/lib/map-layer"
import type { MapLayerRender, MapLayerSpec } from "../types"
import { gated, type ReadOptions } from "./shared"

export const mapKeys = {
  sources: (projectId: string | undefined) => ["map-sources", projectId] as const,
  /** One layer's render, keyed on the project and what the layer reads. */
  layer: (
    projectId: string | undefined,
    layer: Pick<LayerInstance, "type" | "source" | "params">,
  ) => ["map-layer", projectId, layer.type, layer.source, layer.params],
}

/** The render of one layer against a project's current files and networks. */
export const mapLayerQuery = (
  projectId: string,
  layer: Pick<LayerInstance, "type" | "source" | "params">,
) =>
  queryOptions({
    queryKey: mapKeys.layer(projectId, layer),
    refetchOnWindowFocus: true,
    queryFn: async ({ signal }): Promise<MapLayerRender> =>
      unwrapSchema<MapLayerRender>(
        await api.POST("/api/v1/projects/{project_id}/map-layers/render", {
          signal,
          params: { path: { project_id: projectId } },
          body: {
            layer: { id: "render", visible: true, ...layer } as MapLayerSpec,
          },
        }),
      ),
  })

const mapSourcesQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: mapKeys.sources(projectId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/map-sources", {
          signal,
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
  })

/** The files and networks the layer picker offers. */
export function useMapSources(projectId: string | undefined, opts?: ReadOptions) {
  const query = mapSourcesQuery(projectId)
  return useQuery({ ...query, ...gated(query, opts) })
}
