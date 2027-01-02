/**
 * The assistant's LLM configuration, the instance-wide connection and its
 * curated model catalogue.
 */
import {
  queryOptions,
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { toast } from "sonner"
import { api, unwrap, unwrapSchema } from "../client"
import { ApiError } from "../errors"
import type {
  AgentConnectionTestRequest,
  AgentLLMSettingsUpdate,
  AgentModelsResponse,
  AgentModelUpdate,
  InstanceSettingsResponse,
  SettingWriteResponse,
} from "../types"
import { adminKeys } from "./admin"
import { authKeys } from "./auth"
import { showApiError, type ReadOptions } from "./shared"

export const settingsKeys = {
  instance: () => ["settings", "instance"],
  agentModels: () => ["settings", "agent-models"],
}

/** Probe a connection without saving it, so nothing is invalidated and no toast is raised. */
export function useTestAgentConnection() {
  return useMutation({
    mutationFn: async (body: AgentConnectionTestRequest) =>
      unwrap(await api.POST("/api/v1/settings/agent-llm/test", { body })),
    onError: showApiError,
  })
}

/** Fetch, probe and store the endpoint's models. */
const probeAgentModels = async (signal?: AbortSignal) =>
  unwrap(await api.POST("/api/v1/settings/agent-models/refresh", { signal }))

/** The stored models, probed when there are none. */
const agentModelsQuery = () =>
  queryOptions({
    queryKey: settingsKeys.agentModels(),
    queryFn: async ({ signal }): Promise<AgentModelsResponse> => {
      const stored = unwrap(await api.GET("/api/v1/settings/agent-models", { signal }))
      if (stored.models.length > 0) return stored
      try {
        return await probeAgentModels(signal)
      } catch (error) {
        if (signal.aborted) throw error
        // Answered as data, so the query's retry cannot probe again.
        return { ...stored, error: error instanceof Error ? error.message : String(error) }
      }
    },
    // A refetch would drop every listed model that is not stored.
    staleTime: Infinity,
  })

export function useAgentModels(opts?: ReadOptions) {
  return useQuery({ ...agentModelsQuery(), ...opts })
}

const refreshMutationKey = ["settings", "agent-models", "refresh"]

/** Probe the endpoint again and cache the answer. */
export function useRefreshAgentModels() {
  const qc = useQueryClient()
  const queryKey = settingsKeys.agentModels()
  return useMutation({
    mutationKey: refreshMutationKey,
    scope: { id: "agent-models-refresh" },
    mutationFn: async () => {
      await qc.cancelQueries({ queryKey })
      qc.setQueryData(queryKey, await probeAgentModels())
    },
    onSettled: async () => {
      // A failure may have cancelled the first load, so start it again.
      if (qc.getQueryData(queryKey) === undefined) void qc.invalidateQueries({ queryKey })
      // The capability counts the model a refresh seeds.
      await qc.invalidateQueries({ queryKey: authKeys.version() })
    },
  })
}

/** Whether any caller's refresh is running. */
export function useIsRefreshingAgentModels() {
  return useIsMutating({ mutationKey: refreshMutationKey }) > 0
}

/** A write answers with the stored rows only, so keep what only a probe's answer carries. */
function mergeAgentModels(
  cached: AgentModelsResponse,
  answer: AgentModelsResponse,
): AgentModelsResponse {
  const stored = new Map(answer.models.map((m) => [m.id, m]))
  const models = cached.models.map((m) => {
    const row = stored.get(m.id)
    stored.delete(m.id)
    if (row) return { ...row, context_length: m.context_length, available: m.available }
    return {
      ...m,
      enabled: false,
      probe_status: null,
      probe_message: null,
      probe_checked_at: null,
    }
  })
  return {
    ...cached,
    bootstrap_refusal: answer.bootstrap_refusal,
    models: [...models, ...stored.values()],
  }
}

/** Enable, disable or star one model. */
export function useUpdateAgentModel() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AgentModelUpdate) =>
      unwrap(await api.PATCH("/api/v1/settings/agent-models", { body })),
    onSuccess: (answer) => {
      const queryKey = settingsKeys.agentModels()
      const cached = qc.getQueryData<AgentModelsResponse>(queryKey)
      if (cached) qc.setQueryData(queryKey, mergeAgentModels(cached, answer))
      else qc.invalidateQueries({ queryKey })
      qc.invalidateQueries({ queryKey: authKeys.version() })
    },
    onError: showApiError,
  })
}

/** Every instance setting in scope, with its categories in schema order. */
const instanceSettingsQuery = () =>
  queryOptions({
    queryKey: settingsKeys.instance(),
    queryFn: async ({ signal }) =>
      unwrapSchema<InstanceSettingsResponse>(
        await api.GET("/api/v1/settings/instance", { signal }),
      ),
    staleTime: 60_000,
  })

export function useInstanceSettings(opts?: ReadOptions) {
  return useQuery({ ...instanceSettingsQuery(), ...opts })
}

/** A refused write (422) shows under its control, so only other failures toast. */
function showUnlessRefused(error: unknown) {
  if (error instanceof ApiError && error.status === 422) return
  showApiError(error)
}

/** Refresh the model table after a connection write, silently. */
export function useSyncAgentLLM() {
  const qc = useQueryClient()
  const { mutateAsync } = useRefreshAgentModels()
  return async () => {
    const queryKey = settingsKeys.agentModels()
    const cached = qc.getQueryData(queryKey) !== undefined
    try {
      await mutateAsync()
    } catch {
      // The write may have dropped the stored models, so a cached list cannot stay.
      // With none cached the refresh has already started the load again.
      if (cached) await qc.invalidateQueries({ queryKey })
    }
  }
}

/** Save the base URL and key in one write, which answers with its connection test. */
export function useSaveAgentConnection() {
  const qc = useQueryClient()
  const syncAgentLLM = useSyncAgentLLM()
  return useMutation({
    mutationFn: async (body: AgentLLMSettingsUpdate) =>
      unwrap(await api.PUT("/api/v1/settings/agent-llm", { body })),
    onSuccess: async () => {
      void syncAgentLLM()
      await qc.invalidateQueries({ queryKey: settingsKeys.instance() })
    },
    onError: showUnlessRefused,
  })
}

/**
 * Replaces the cached rows of the field and of each credential the write cleared, and stales
 * what that setting shows up in.
 */
function useFieldMutation<TVars>(request: (vars: TVars) => Promise<SettingWriteResponse>) {
  const qc = useQueryClient()
  const syncAgentLLM = useSyncAgentLLM()
  return useMutation({
    mutationFn: request,
    onSuccess: ({ cleared, ...field }) => {
      const rows = new Map([field, ...cleared].map((row) => [row.name, row]))
      qc.setQueryData<InstanceSettingsResponse>(
        settingsKeys.instance(),
        (list) =>
          list && {
            ...list,
            fields: list.fields.map((f) => rows.get(f.name) ?? f),
          },
      )
      for (const { label } of cleared) {
        toast.warning(`${label} cleared. Enter it again for the new address.`)
      }
      if (field.name.startsWith("agent.llm_")) {
        void syncAgentLLM()
        return
      }
      if (field.name === "billing.llm_prices") {
        // Marked in place, as a refetch would drop every listed model that is not stored.
        const prices = (field.value ?? {}) as Record<string, unknown>
        qc.setQueryData<AgentModelsResponse>(
          settingsKeys.agentModels(),
          (list) =>
            list && {
              ...list,
              models: list.models.map((m) => ({ ...m, priced: Object.hasOwn(prices, m.id) })),
            },
        )
      }
      if (field.name === "billing.backend_core_hour_rates") {
        qc.invalidateQueries({ queryKey: adminKeys.backends() })
      }
      qc.invalidateQueries({ queryKey: authKeys.version() })
    },
    onError: showUnlessRefused,
  })
}

/** Write one setting, where `value: null` clears it like a reset. */
export function useWriteSetting() {
  return useFieldMutation(async ({ name, value }: { name: string; value: unknown }) =>
    unwrapSchema<SettingWriteResponse>(
      await api.PUT("/api/v1/settings/instance/{name}", {
        params: { path: { name } },
        body: { value: value as never },
      }),
    ),
  )
}

/** Clear one setting's override, by name. */
export function useResetSetting() {
  return useFieldMutation(async (name: string) =>
    unwrapSchema<SettingWriteResponse>(
      await api.DELETE("/api/v1/settings/instance/{name}", {
        params: { path: { name } },
      }),
    ),
  )
}
