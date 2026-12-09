import { useQueries } from "@tanstack/react-query"
import { fileStateText } from "@/features/charts/fileState"
import { fileState } from "@/lib/api/queries"
import { POLL_MS, READY_REFETCH_MS } from "./chart-query"
import type { LayerInstance, LayerRegistry, LayerState, LoadContext } from "./contract"

/** Each instance's load as a `LayerState`, keyed by instance id. */
export function useLayerStates(
  registry: LayerRegistry,
  instances: LayerInstance[],
  ctx: LoadContext,
): Record<string, LayerState<unknown>> {
  return useQueries({
    queries: instances.map((instance) => ({
      ...registry.get(instance.type).load(instance.source, instance.params, ctx),
      throwOnError: false,
      refetchInterval: (q: { state: { error: unknown; data: unknown } }) => {
        const state = fileState(q.state.error)?.state
        if (state === "filling" || state === "live") return POLL_MS
        return q.state.data ? READY_REFETCH_MS : false
      },
    })),
    combine: (results) =>
      Object.fromEntries(
        results.map((r, i): [string, LayerState<unknown>] => {
          const id = instances[i]!.id
          if (r.data?.state === "missing") return [id, { kind: "missing", path: r.data.path }]
          if (r.data) return [id, { kind: "ready", hash: r.data.hash, data: r.data.data }]
          if (r.error) {
            const state = fileState(r.error)
            return [
              id,
              {
                kind: "state",
                text: state ? fileStateText(state) : r.error.message,
                ...(state ? { code: state.state } : {}),
              },
            ]
          }
          return [id, { kind: "pending" }]
        }),
      ),
  })
}
