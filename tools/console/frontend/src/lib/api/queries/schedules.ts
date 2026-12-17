/** The Schedules page's queries and mutations. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap, type Settings, type Schedule, type ScheduleIn } from "@/lib/api/client"
import { keys } from "./keys"

export const BATCH_POLL_MS = 5000

/** The editable fields of a row, i.e. the body a PUT carries. */
export function toScheduleIn(schedule: Schedule): ScheduleIn {
  return {
    name: schedule.name,
    schedule: schedule.schedule,
    kinds: schedule.kinds,
    tier: schedule.tier,
    only_names: schedule.only_names,
    trials: schedule.trials,
    until: schedule.until,
    reuse: schedule.reuse,
    aa: schedule.aa,
    token_cap: schedule.token_cap,
    eur_cap: schedule.eur_cap,
    enabled: schedule.enabled,
  }
}

const isActive = (b: { state: string }) => b.state === "queued" || b.state === "running"

/** The schedule rows carry last_batch/last_state, so they poll while any batch is queued or running. */
export function useSchedules() {
  const qc = useQueryClient()
  return useQuery({
    queryKey: keys.schedules(),
    queryFn: async () => unwrap(await api.GET("/api/schedules")),
    refetchInterval: () => (qc.getQueryData<{ state: string }[]>(keys.batches())?.some(isActive) ? BATCH_POLL_MS : false),
  })
}

/** Every batch, refetched every 5 s while any is queued or running. */
export function useBatches() {
  return useQuery({
    queryKey: keys.batches(),
    queryFn: async () => unwrap(await api.GET("/api/batches")),
    refetchInterval: (query) =>
      query.state.data?.some(isActive) ? BATCH_POLL_MS : false,
  })
}

export function useSettings() {
  return useQuery({
    queryKey: keys.settings(),
    queryFn: async () => unwrap(await api.GET("/api/settings")),
  })
}

export function useCreateSchedule() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ScheduleIn) => unwrap(await api.POST("/api/schedules", { body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.schedules() }),
  })
}

export function useUpdateSchedule() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, body }: { id: number; body: ScheduleIn }) =>
      unwrap(await api.PUT("/api/schedules/{schedule_id}", { params: { path: { schedule_id: id } }, body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.schedules() }),
  })
}

export function useDeleteSchedule() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) => {
      // 204 has no body, which `unwrap` treats as broken, so check the status here.
      const result = await api.DELETE("/api/schedules/{schedule_id}", { params: { path: { schedule_id: id } } })
      if (!result.response.ok) unwrap({ error: result.error, response: result.response })
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.schedules() }),
  })
}

/** Queues a batch for the schedule regardless of schedule or the unchanged check. */
export function useRunSchedule() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: number) =>
      unwrap(await api.POST("/api/schedules/{schedule_id}/run", { params: { path: { schedule_id: id } } })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.batches() })
      qc.invalidateQueries({ queryKey: keys.schedules() })
    },
  })
}

export function useCancelBatch() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (batch: string) =>
      unwrap(await api.POST("/api/batches/{batch}/cancel", { params: { path: { batch } } })),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.batches() })
      qc.invalidateQueries({ queryKey: keys.schedules() })
    },
  })
}

export function useSaveSettings() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: Settings) => unwrap(await api.PUT("/api/settings", { body })),
    onSuccess: (data) => qc.setQueryData(keys.settings(), data),
  })
}
