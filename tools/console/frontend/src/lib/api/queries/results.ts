/** The eval results queries and mutations: overview, batches, trials, compare and cases. */
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query"
import { api, unwrap } from "@/lib/api/client"
import { keys } from "./keys"

export const BATCH_POLL_MS = 5000

export const isActive = (b: { state: string }) => b.state === "queued" || b.state === "running"

/** The overview, refetched every 5 s while a batch it shows is queued or running. */
export function useOverview() {
  return useQuery({
    queryKey: keys.overview(),
    queryFn: async () => unwrap(await api.GET("/api/overview")),
    refetchInterval: (query) => {
      const data = query.state.data
      const shown = data ? [...data.active, ...data.tiers.map((t) => t.batch)] : []
      return shown.some(isActive) ? BATCH_POLL_MS : false
    },
  })
}

/** The newest batches, refetched every 5 s while any is queued or running. */
export function useBatches(limit?: number) {
  return useQuery({
    queryKey: keys.batches(limit),
    queryFn: async () => unwrap(await api.GET("/api/batches", { params: { query: { limit } } })),
    refetchInterval: (query) => (query.state.data?.some(isActive) ? BATCH_POLL_MS : false),
  })
}

export function useBatch(batch: string) {
  return useQuery({
    queryKey: keys.batch(batch),
    queryFn: async () => unwrap(await api.GET("/api/batches/{batch}", { params: { path: { batch } } })),
    refetchInterval: (query) => (query.state.data && isActive(query.state.data) ? BATCH_POLL_MS : false),
  })
}

/** The trials of a batch, refetched every 5 s while `active` (the batch is queued or running). */
export function useBatchTrials(batch: string, active = false) {
  return useQuery({
    queryKey: keys.batchTrials(batch),
    queryFn: async () => unwrap(await api.GET("/api/batches/{batch}/trials", { params: { path: { batch } } })),
    refetchInterval: active ? BATCH_POLL_MS : false,
  })
}

/** What changed from `against` to `batch`, only fetched once `against` is chosen. */
export function useCompare(batch: string, against: string | null | undefined) {
  return useQuery({
    queryKey: keys.compare(batch, against ?? ""),
    enabled: !!against,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/batches/{batch}/compare", {
          params: { path: { batch }, query: { against: against ?? "" } },
        }),
      ),
  })
}

export function useCase(key: string) {
  return useQuery({
    queryKey: keys.case(key),
    queryFn: async () => unwrap(await api.GET("/api/cases/{key}", { params: { path: { key } } })),
  })
}

function invalidateResults(qc: QueryClient, batch: string) {
  return Promise.all([
    qc.invalidateQueries({ queryKey: keys.overview() }),
    qc.invalidateQueries({ queryKey: keys.batches() }),
    qc.invalidateQueries({ queryKey: keys.batch(batch) }),
    qc.invalidateQueries({ queryKey: keys.schedules() }),
  ])
}

export function useCancelBatch() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (batch: string) =>
      unwrap(await api.POST("/api/batches/{batch}/cancel", { params: { path: { batch } } })),
    onSuccess: (_row, batch) => invalidateResults(qc, batch),
  })
}

/** Queues a batch for the schedule regardless of schedule or the unchanged check. */
export function useRunSchedule() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) =>
      unwrap(await api.POST("/api/schedules/{schedule_id}/run", { params: { path: { schedule_id: id } } })),
    onSuccess: (row) => invalidateResults(qc, row.batch),
  })
}
