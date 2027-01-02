/**
 * The write hooks' refresh order: an assistant connection write refreshes the
 * model table (which syncs the catalogue and seeds the default model) before
 * the capability is refetched.
 */
import { act, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { SettingField, SettingWriteResponse } from "@/lib/api/types"
import { recordInvalidations, renderAppHook } from "@/test/query-harness"
import { adminKeys } from "./admin"
import { authKeys } from "./auth"
import {
  settingsKeys,
  useAgentModels,
  useResetSetting,
  useSyncAgentLLM,
  useWriteSetting,
} from "./settings"

const field = (name: string): SettingField => ({
  name,
  label: name,
  env_var: `PYPSA_APP_${name.replace(".", "_").toUpperCase()}`,
  category: "Assistant",
  description: "",
  control: "string",
  options: null,
  nullable: true,
  editable: "live",
  scope: "both",
  source: "override",
  value: "x",
  default: null,
  is_set: true,
  locked: false,
  locked_by: null,
  pending_restart: false,
})

/** The answer to a write of `row`, with the credentials it cleared. */
const written = (row: SettingField, cleared: SettingField[] = []): SettingWriteResponse => ({
  ...row,
  cleared,
})

const MODELS_PATH = "/api/v1/settings/agent-models"
const REFRESH_PATH = `${MODELS_PATH}/refresh`
const VERSION_PATH = "/api/v1/version/"
const BASE_PATH = "/api/v1/settings/instance/agent.llm_base_url"

/** Paths requested from now on, in order, as the stub records them. */
function requestsSince(stub: { requests: { path: string }[] }, from: number) {
  return stub.requests.slice(from).map((r) => r.path)
}

describe("settings write hooks", () => {
  it.each([
    [
      "write",
      () => useWriteSetting(),
      (h: ReturnType<typeof useWriteSetting>) =>
        h.mutateAsync({ name: "agent.llm_base_url", value: "https://x.test/v1" }),
    ],
    [
      "reset",
      () => useResetSetting(),
      (h: ReturnType<typeof useResetSetting>) => h.mutateAsync("agent.llm_base_url"),
    ],
  ] as const)(
    "%s requests the agent models refresh before the version, with no models query cached",
    async (_label, hook, run) => {
      const { result, client, stub } = renderAppHook(hook as never)
      stub.route(BASE_PATH, written(field("agent.llm_base_url")))
      stub.route(REFRESH_PATH, { models: [], error: null, bootstrap_refusal: null })
      await waitFor(() => expect(stub.requests.some((r) => r.path === VERSION_PATH)).toBe(true))
      expect(client.getQueryData(settingsKeys.agentModels())).toBeUndefined()
      const from = stub.requests.length

      await act(() => (run as (h: unknown) => Promise<unknown>)(result.current))
      await waitFor(() => expect(requestsSince(stub, from)).toContain(VERSION_PATH))
      const paths = requestsSince(stub, from)
      expect(paths.indexOf(REFRESH_PATH)).toBeGreaterThan(-1)
      expect(paths.indexOf(REFRESH_PATH)).toBeLessThan(paths.indexOf(VERSION_PATH))
      expect(stub.requests.find((r) => r.path === REFRESH_PATH)?.method).toBe("POST")
    },
  )

  it("still refetches the version when the models refresh fails", async () => {
    const { result, stub } = renderAppHook(() => useWriteSetting())
    stub.route(BASE_PATH, written(field("agent.llm_base_url")))
    stub.route(REFRESH_PATH, { detail: "boom" }, 500)
    await waitFor(() => expect(stub.requests.some((r) => r.path === VERSION_PATH)).toBe(true))
    const from = stub.requests.length
    await act(() =>
      result.current.mutateAsync({ name: "agent.llm_base_url", value: "https://x.test/v1" }),
    )
    await waitFor(() => expect(requestsSince(stub, from)).toContain(VERSION_PATH))
    expect(requestsSince(stub, from).indexOf(REFRESH_PATH)).toBeLessThan(
      requestsSince(stub, from).indexOf(VERSION_PATH),
    )
  })

  it("replaces the cleared credential's cached row and keeps `cleared` off the rows", async () => {
    const { result, client, stub } = renderAppHook(() => useWriteSetting())
    const host = { ...field("auth.smtp_host"), value: "other.test" }
    const password = { ...field("auth.smtp_password"), value: null, is_set: false }
    stub.route("/api/v1/settings/instance/auth.smtp_host", written(host, [password]))
    client.setQueryDefaults(settingsKeys.instance(), { gcTime: Infinity })
    client.setQueryData(settingsKeys.instance(), {
      categories: [],
      fields: [field("auth.smtp_host"), field("auth.smtp_password"), field("other")],
    })
    await act(() => result.current.mutateAsync({ name: "auth.smtp_host", value: "other.test" }))
    expect(client.getQueryData(settingsKeys.instance())).toEqual({
      categories: [],
      fields: [host, password, field("other")],
    })
  })

  it("invalidates the version at once for a non-assistant setting", async () => {
    const { result, client, stub } = renderAppHook(() => useWriteSetting())
    stub.route("/api/v1/settings/instance/other", written(field("other")))
    const seen = recordInvalidations(client)
    await act(() => result.current.mutateAsync({ name: "other", value: "y" }))
    expect(seen).toEqual([authKeys.version()])
    expect(stub.requests.some((r) => r.path.startsWith(MODELS_PATH))).toBe(false)
  })
})

describe("price writes", () => {
  const PRICES = "billing.llm_prices"
  const RATES = "billing.backend_core_hour_rates"

  const useBoth = () => ({ write: useWriteSetting(), reset: useResetSetting() })

  it.each(["write", "reset"] as const)(
    "%s of the model prices re-marks a cached model list without a request",
    async (kind) => {
      const { result, client, stub } = renderAppHook(useBoth)
      stub.route(`/api/v1/settings/instance/${PRICES}`, {
        ...written(field(PRICES)),
        value: { "new/priced": { input: 0, output: 0 } },
      })
      const list = (oldPriced: boolean, newPriced: boolean) => ({
        models: [
          { id: "old/priced", enabled: true, priced: oldPriced },
          { id: "new/priced", enabled: false, priced: newPriced },
        ],
        error: null,
        bootstrap_refusal: null,
      })
      client.setQueryDefaults(settingsKeys.agentModels(), { gcTime: Infinity })
      client.setQueryData(settingsKeys.agentModels(), list(true, false))
      await act(() =>
        kind === "write"
          ? result.current.write.mutateAsync({ name: PRICES, value: {} })
          : result.current.reset.mutateAsync(PRICES),
      )
      expect(client.getQueryData(settingsKeys.agentModels())).toEqual(list(false, true))
      expect(stub.requests.some((r) => r.path.startsWith(MODELS_PATH))).toBe(false)
    },
  )

  it.each(["write", "reset"] as const)(
    "%s of the model prices probes nothing with no cached list",
    async (kind) => {
      const { result, stub } = renderAppHook(useBoth)
      stub.route(`/api/v1/settings/instance/${PRICES}`, written(field(PRICES)))
      await act(() =>
        kind === "write"
          ? result.current.write.mutateAsync({ name: PRICES, value: {} })
          : result.current.reset.mutateAsync(PRICES),
      )
      expect(stub.requests.some((r) => r.path.startsWith(MODELS_PATH))).toBe(false)
    },
  )

  it("stales the backend list after a rate write", async () => {
    const { result, client, stub } = renderAppHook(() => useWriteSetting())
    stub.route(`/api/v1/settings/instance/${RATES}`, written(field(RATES)))
    const seen = recordInvalidations(client)
    await act(() => result.current.mutateAsync({ name: RATES, value: {} }))
    expect(seen).toEqual([adminKeys.backends(), authKeys.version()])
  })
})

describe("agent models first load", () => {
  const empty = { models: [], error: null, bootstrap_refusal: null }

  it("rethrows an abort of the automatic probe instead of caching it as an answer", async () => {
    const { result, client, stub } = renderAppHook(() => useAgentModels({ enabled: false }))
    stub.route(MODELS_PATH, empty)
    let release = () => {}
    stub.route(REFRESH_PATH, () => new Promise((resolve) => (release = () => resolve(empty))), 200)
    const loading = result.current.refetch()
    await waitFor(() => expect(stub.requests.some((r) => r.path === REFRESH_PATH)).toBe(true))
    await act(() => client.cancelQueries({ queryKey: settingsKeys.agentModels() }))
    release()
    await act(() => loading)
    expect(client.getQueryData(settingsKeys.agentModels())).toBeUndefined()
  })

  it("loads the list again when a sync fails while the first load is running", async () => {
    const { result, client, stub } = renderAppHook(() => ({
      models: useAgentModels(),
      sync: useSyncAgentLLM(),
    }))
    let release = () => {}
    let reads = 0
    stub.route(
      MODELS_PATH,
      () => (++reads === 1 ? new Promise((resolve) => (release = () => resolve(empty))) : empty),
      200,
    )
    stub.route(REFRESH_PATH, { detail: "boom" }, 500)
    await waitFor(() => expect(reads).toBe(1))
    await act(() => result.current.sync())
    release()
    await waitFor(() =>
      expect(client.getQueryData(settingsKeys.agentModels())).toMatchObject({ error: "boom" }),
    )
  })

  it("drops the old provider's models when a sync fails", async () => {
    const { result, client, stub } = renderAppHook(() => ({
      models: useAgentModels(),
      sync: useSyncAgentLLM(),
    }))
    stub.route(MODELS_PATH, empty)
    stub.route(REFRESH_PATH, { detail: "boom" }, 500)
    await waitFor(() => expect(result.current.models.isSuccess).toBe(true))
    client.setQueryData(settingsKeys.agentModels(), { ...empty, models: [{ id: "old/model" }] })
    await act(() => result.current.sync())
    await waitFor(() =>
      expect(client.getQueryData(settingsKeys.agentModels())).toEqual({ ...empty, error: "boom" }),
    )
  })
})
