/** Map documents, the picker's sources and the server render of a layer. */
import {
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"
import { api, unwrap, unwrapSchema, unwrapVoid } from "../client"
import type { LayerInstance } from "@/features/map/layers/contract"
import type { MapLayerRender, MapLayerSpec, MapResponse, MapSpec } from "../types"
import { gated, showApiError, toast, type ReadOptions } from "./shared"

/** A save refused because someone else saved first. */
export class MapConflictError extends Error {
  current?: MapResponse

  constructor(current?: MapResponse) {
    super("This map changed since you opened it.")
    this.name = "MapConflictError"
    this.current = current
  }
}

export const mapKeys = {
  lists: () => ["maps"] as const,
  list: (projectId: string | undefined) => ["maps", projectId] as const,
  detail: (id: string | undefined) => ["map", id] as const,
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
        await api.POST("/api/v1/maps/layers/render", {
          signal,
          body: {
            project_id: projectId,
            layer: { id: "render", visible: true, ...layer } as MapLayerSpec,
          },
        }),
      ),
  })

export const mapsQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: mapKeys.list(projectId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/maps/", {
          signal,
          params: { query: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
  })

/** Every map of a project, newest first. */
export function useMaps(projectId: string | undefined, opts?: ReadOptions) {
  const query = mapsQuery(projectId)
  return useQuery({ ...query, ...gated(query, opts) })
}

export const mapQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: mapKeys.detail(id),
    queryFn: async ({ signal }) =>
      unwrapSchema<MapResponse>(
        await api.GET("/api/v1/maps/{map_id}", {
          signal,
          params: { path: { map_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: 60_000,
  })

export function useMap(id: string | undefined, opts?: ReadOptions) {
  const query = mapQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

export const mapSourcesQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: mapKeys.sources(projectId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/maps/sources", {
          signal,
          params: { query: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
  })

/** The files and networks the layer picker offers. */
export function useMapSources(projectId: string | undefined, opts?: ReadOptions) {
  const query = mapSourcesQuery(projectId)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** The newer of two ISO version tokens, compared as text so microseconds count, a tie gives `b`. */
export const newerToken = (a: string | undefined, b: string): string =>
  a !== undefined && a > b ? a : b

/** Cache `map` as its detail unless a newer version is already cached. */
function cacheIfNewer(qc: QueryClient, map: MapResponse): void {
  const cached = qc.getQueryData<MapResponse>(mapKeys.detail(map.id))
  if (!cached || newerToken(cached.updated_at, map.updated_at) === map.updated_at)
    qc.setQueryData(mapKeys.detail(map.id), map)
}

/**
 * PUT a map with its base version, throwing `MapConflictError` when refused.
 * `live` says whether the caller still wants the 409 copy cached; a discarded draft does not.
 */
export async function putMap(
  qc: QueryClient,
  id: string,
  body: { updated_at: string; name?: string; spec?: MapSpec },
  live: () => boolean = () => true,
): Promise<MapResponse> {
  const result = await api.PUT("/api/v1/maps/{map_id}", {
    params: { path: { map_id: id } },
    body,
  })
  if (result.response.status === 409) {
    const current = (result.error as { map?: MapResponse } | undefined)?.map
    // A reopen must not rebuild from an older token.
    if (current && live()) cacheIfNewer(qc, current)
    qc.invalidateQueries({ queryKey: mapKeys.lists() })
    throw new MapConflictError(current)
  }
  const map = unwrapSchema<MapResponse>(result)
  cacheIfNewer(qc, map)
  qc.invalidateQueries({ queryKey: mapKeys.lists() })
  return map
}

/** Duplicate a map; the copy opens nothing, the list refreshes. */
export async function duplicateMap(qc: QueryClient, id: string): Promise<MapResponse> {
  const map = unwrapSchema<MapResponse>(
    await api.POST("/api/v1/maps/{map_id}/duplicate", {
      params: { path: { map_id: id } },
    }),
  )
  qc.setQueryData(mapKeys.detail(map.id), map)
  qc.invalidateQueries({ queryKey: mapKeys.lists() })
  toast.success("Map duplicated")
  return map
}

export function useDuplicateMap() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => duplicateMap(qc, id),
    onError: showApiError,
  })
}

export function useDeleteMap() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/maps/{map_id}", {
          params: { path: { map_id: id } },
        }),
      ),
    onSuccess: (_data, id) => {
      toast.success("Map deleted")
      // Reset, not remove: a mounted pane refetches and meets the 404.
      qc.resetQueries({ queryKey: mapKeys.detail(id) })
      qc.invalidateQueries({ queryKey: mapKeys.lists() })
    },
    onError: showApiError,
  })
}

/** Create a map in a project and return it; the caller decides where it opens and how a failure shows. */
export async function createMap(
  qc: QueryClient,
  projectId: string,
  name?: string,
  spec?: MapSpec,
): Promise<MapResponse> {
  const map = unwrapSchema<MapResponse>(
    await api.POST("/api/v1/maps/", {
      body: {
        project_id: projectId,
        name: name ?? "Untitled map",
        ...(spec ? { spec } : {}),
      },
    }),
  )
  qc.setQueryData(mapKeys.detail(map.id), map)
  await qc.invalidateQueries({ queryKey: mapKeys.lists() })
  return map
}

/** Rename a map that has no open draft, with `token` as the version the caller saw. */
export async function renameMapById(
  qc: QueryClient,
  id: string,
  name: string,
  token: string,
): Promise<void> {
  const current = qc.getQueryData<MapResponse>(mapKeys.detail(id))
  await putMap(qc, id, {
    name,
    updated_at: newerToken(current?.updated_at, token),
  })
}
