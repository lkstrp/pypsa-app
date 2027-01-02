/** The chart reads, what an address shows and a definition drawn fresh by the server. */
import {
  queryOptions,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryFilters,
} from "@tanstack/react-query"
import { api, unwrapSchema } from "../client"
import { ApiError } from "../errors"
import type { ChartDefinition, ChartRenderResponse, ResolvedChart } from "../types"
import { isConverting, refusalPollMs, useConversionWait } from "./networks"
import { gated, type ReadOptions } from "./shared"

export const chartKeys = {
  /** One inline definition's render, keyed on the request body as sent. */
  render: (projectId: string | undefined, definition: ChartDefinition | null, version?: string) => [
    "chart-render",
    projectId,
    definition,
    ...(version === undefined ? [] : [version]),
  ],
  /** Prefix of every resolved address. */
  resolved: () => ["chart-address"],
  /** Prefix of the addresses a write can move, which pinned ones sit outside. */
  latest: () => [...chartKeys.resolved(), "latest"],
  byAddress: (projectId: string, address: string) => [...chartKeys.latest(), projectId, address],
  everyPinned: () => [...chartKeys.resolved(), "pinned"],
  pinned: (projectId: string, address: string) => [...chartKeys.everyPinned(), projectId, address],
}

const isPinned = (address: string) => address.startsWith("chart:") && /@\d+$/.test(address)

/**
 * The chart `address` shows. A refusal is returned as `error`, never thrown.
 * Without `enabled` it answers from the cache only.
 */
export function useResolvedChart(projectId: string, address: string, enabled = true) {
  const freshness = isPinned(address)
    ? { queryKey: chartKeys.pinned(projectId, address), staleTime: "static" as const }
    : { queryKey: chartKeys.byAddress(projectId, address) }
  const qc = useQueryClient()
  const resolved = useQuery({
    ...freshness,
    queryFn: async ({ signal }): Promise<ResolvedChart> =>
      unwrapSchema<ResolvedChart>(
        await api.GET("/api/v1/projects/{project_id}/charts/by-address", {
          signal,
          params: { path: { project_id: projectId }, query: { address } },
        }),
      ),
    enabled: enabled && !!projectId && !!address,
    throwOnError: false,
    refetchInterval: (q) => refusalPollMs(qc, projectId, q.state.error),
  })
  useConversionWait(projectId, enabled && isConverting(resolved.error))
  return resolved
}

/** The newest version of the chart `address` shows, which the static read of a pin misses. */
export function useNewestVersion(projectId: string, address: string, enabled = true) {
  const unpinned = isPinned(address) ? address.replace(/@\d+$/, "") : address
  return useResolvedChart(projectId, unpinned, enabled).data?.newest
}

/** Note in every cached read that a chart document is now listed, ahead of any reread. */
export function markListed(qc: QueryClient, documentId: string): void {
  qc.setQueriesData<ResolvedChart>({ queryKey: chartKeys.resolved() }, (old) =>
    old?.document_id === documentId ? { ...old, listed: true } : old,
  )
}

/** Refetch the changed documents' pinned reads, which are static and so missed by invalidation. */
export function rereadPinned(qc: QueryClient, moved: (chart: ResolvedChart) => boolean): void {
  const filters: QueryFilters = {
    queryKey: chartKeys.everyPinned(),
    predicate: (q) => {
      const chart = q.state.data as ResolvedChart | undefined
      return !!chart && moved(chart)
    },
  }
  qc.removeQueries({ ...filters, type: "inactive" })
  for (const query of qc.getQueryCache().findAll(filters))
    void query.fetch(undefined, { cancelRefetch: true }).catch(() => {})
}

/** Why the address has nothing left to show, null for any other outcome. */
export function missingReason(error: unknown): string | null {
  return error instanceof ApiError && error.status === 404 ? error.message : null
}

/**
 * One definition rendered against a project's current records; a 404 or 422 is definitive and not retried.
 */
const chartRenderQuery = (
  projectId: string | undefined,
  definition: ChartDefinition | null,
  version?: string,
) =>
  queryOptions({
    queryKey: chartKeys.render(projectId, definition, version),
    queryFn: async ({ signal }): Promise<ChartRenderResponse> =>
      unwrapSchema<ChartRenderResponse>(
        await api.POST("/api/v1/charts/render", {
          signal,
          body: { project_id: projectId!, definition: definition! },
        }),
      ),
    enabled: !!projectId && !!definition,
  })

export function useChartRender(
  projectId: string | undefined,
  definition: ChartDefinition | null,
  opts?: ReadOptions,
  /** A board's version, part of the key so a changed board draws afresh. */
  version?: string,
) {
  const qc = useQueryClient()
  const query = chartRenderQuery(projectId, definition, version)
  const render = useQuery({
    ...query,
    // Placeholder only within one project.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === projectId ? previous : undefined,
    refetchInterval: (q) => refusalPollMs(qc, projectId, q.state.error),
    ...gated(query, opts),
  })
  useConversionWait(projectId, isConverting(render.error))
  return render
}
