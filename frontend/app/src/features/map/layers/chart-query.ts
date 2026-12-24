/** The bridge between a layer instance and today's chart definition and render route. */
import type { QueryFunctionContext } from "@tanstack/react-query"
import { mapLayerQuery } from "@/lib/api/queries"
import type { MapLayerRender } from "@/lib/api/types"
import type { LayerInstance, LayerLoad, LoadContext, QueryOptions } from "./contract"

/** The 5 s re-ask while a run holds a file live. */
export const POLL_INTERVAL = 5000

/**
 * How often a ready layer re-asks, so a rewritten source shows up. Long, since every
 * re-ask spends the user's shared expensive-route rate limit.
 */
export const READY_REFETCH_INTERVAL = 5 * 60_000

/** The layer render query, its envelope as a `LayerLoad` with the chart response as data. */
export function layerLoad<D>(
  instance: Pick<LayerInstance, "type" | "source" | "params">,
  ctx: LoadContext,
): QueryOptions<LayerLoad<D>> {
  const query = mapLayerQuery(ctx.projectId, instance)
  return {
    ...query,
    // A window focus re-asks only once the render is this old.
    staleTime: READY_REFETCH_INTERVAL,
    queryFn: async (context: QueryFunctionContext) => {
      const render = await (query.queryFn as (c: QueryFunctionContext) => Promise<MapLayerRender>)(
        context,
      )
      return render.state === "ready"
        ? { state: "ready", hash: render.hash, data: render.chart as unknown as D }
        : { state: "missing", path: render.path }
    },
  } as unknown as QueryOptions<LayerLoad<D>>
}
