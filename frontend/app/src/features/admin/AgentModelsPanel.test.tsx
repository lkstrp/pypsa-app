/** The connection form, the curated model table and the tier selects. */
import { QueryClientProvider } from "@tanstack/react-query"
import { act, renderHook, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type {
  AgentConnectionTestResult,
  AgentLLMSaveResponse,
  AgentModelsResponse,
  InstanceSettingsResponse,
  SettingField,
} from "@/lib/api/types"
import {
  apiRequests,
  renderApp,
  routeAuth,
  stubFetch,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import { useWriteSetting } from "@/lib/api/queries"
import { AgentModelsPanel } from "./AgentModelsPanel"

const LIST_PATH = "/api/v1/settings/instance"
const BASE_PATH = `${LIST_PATH}/agent.llm_base_url`
const SAVE_PATH = "/api/v1/settings/agent-llm"
const TEST_PATH = `${SAVE_PATH}/test`
const MODELS_PATH = "/api/v1/settings/agent-models"
const REFRESH_PATH = `${MODELS_PATH}/refresh`

const field = (name: string, patch: Partial<SettingField> = {}): SettingField => ({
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
  source: "default",
  value: null,
  default: null,
  is_set: false,
  locked: false,
  locked_by: null,
  pending_restart: false,
  ...patch,
})

const BASE_FIELD = field("agent.llm_base_url", {
  value: "https://api.openai.com/v1",
  source: "override",
})
const KEY_FIELD = field("agent.llm_api_key", { control: "secret", is_set: true })

const TEST_OK: AgentConnectionTestResult = {
  outcome: "ok",
  model_count: 12,
  status_code: null,
  message: null,
}

const SAVED: AgentLLMSaveResponse = {
  base_url: "https://x.test/v1",
  has_api_key: true,
  configured: true,
  test: TEST_OK,
}

const listing = (fields: SettingField[]): InstanceSettingsResponse => ({
  categories: ["Assistant"],
  fields,
})

/** A naive-UTC timestamp (no trailing Z), the shape the backend serializes. */
const minutesAgo = (n: number) => new Date(Date.now() - n * 60_000).toISOString().replace("Z", "")

const PROBE_NONE = { probe_status: null, probe_message: null, probe_checked_at: null } as const

const MODELS: AgentModelsResponse = {
  error: null,
  bootstrap_refusal: null,
  models: [
    {
      id: "openai/gpt-4o",
      context_length: 128000,
      enabled: true,
      available: true,
      priced: true,
      ...PROBE_NONE,
    },
    {
      id: "openai/gpt-4o-mini",
      context_length: 128000,
      enabled: false,
      available: true,
      priced: true,
      ...PROBE_NONE,
    },
    {
      id: "anthropic/claude-3",
      context_length: 200000,
      enabled: false,
      available: true,
      priced: true,
      ...PROBE_NONE,
    },
    {
      id: "mistral-large",
      context_length: null,
      enabled: true,
      available: false,
      priced: true,
      ...PROBE_NONE,
    },
  ],
}

/** MODELS with `patch` merged onto the row `id`. */
const withRow = (
  id: string,
  patch: Partial<AgentModelsResponse["models"][number]>,
): AgentModelsResponse => ({
  ...MODELS,
  models: MODELS.models.map((m) => (m.id === id ? { ...m, ...patch } : m)),
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function setup(
  models: AgentModelsResponse = MODELS,
  fields: SettingField[] = [BASE_FIELD, KEY_FIELD],
) {
  http.route(LIST_PATH, listing(fields))
  http.route(MODELS_PATH, models)
  http.route(REFRESH_PATH, models)
  const { client } = renderApp(<AgentModelsPanel />, { stub: http })
  return { client }
}

const puts = () => apiRequests(http).filter((r) => r.method === "PUT")

describe("AgentModelsPanel connection form", () => {
  it("renders the resolved base URL and never a key value", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const apiKey = screen.getByLabelText("API key") as HTMLInputElement
    expect(apiKey.value).toBe("")
    expect(apiKey.placeholder).toBe("Saved")
  })

  const typeBase = async (url: string) => {
    const base = await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.clear(base)
    if (url) await userEvent.type(base, url)
  }
  const typeKey = (key: string) => userEvent.type(screen.getByLabelText("API key"), key)
  const save = () => userEvent.click(screen.getByRole("button", { name: "Save" }))

  it.each([
    ["the base URL", "https://x.test/v1", "", { base_url: "https://x.test/v1" }],
    ["a blank base URL as null", "", "", { base_url: null }],
    ["both", "https://x.test/v1", " sk-new ", { base_url: "https://x.test/v1", api_key: "sk-new" }],
  ])("saves %s in one request", async (_label, url, key, body) => {
    setup()
    http.route(SAVE_PATH, SAVED)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled()
    await typeBase(url)
    if (key) await typeKey(key)
    await save()

    expect(await screen.findByRole("status")).toHaveTextContent("Reachable · 12 models listed")
    expect(puts().map((r) => [r.path, r.body])).toEqual([[SAVE_PATH, body]])
    expect(apiRequests(http).some((r) => r.path === TEST_PATH)).toBe(false)
  })

  it("saves a typed key alone when the base URL is untouched", async () => {
    setup()
    http.route(SAVE_PATH, SAVED)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await typeKey("sk-new")
    await save()

    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]?.body).toEqual({ api_key: "sk-new" })
  })

  it.each([
    ["the base URL", "agent.llm_base_url: not this URL", "not this URL", "Base URL", "API key"],
    ["the key", "agent.llm_api_key: not this key", "not this key", "API key", "Base URL"],
    ["the base URL without a field", "too long", "too long", "Base URL", "API key"],
    ["the body", [{ msg: "x" }], "That request was not accepted.", "Base URL", "API key"],
  ])("shows a refusal of %s under its field", async (_label, detail, text, bad, good) => {
    setup()
    http.route(SAVE_PATH, { detail }, 422)
    await typeBase("https://x.test/v1")
    await typeKey("sk-bad")
    await save()

    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByLabelText(bad)).toBeInvalid()
    expect(screen.getByLabelText(good)).not.toBeInvalid()
    expect(screen.getByLabelText("Base URL")).toHaveValue("https://x.test/v1")
    expect(screen.getByLabelText("API key")).toHaveValue("sk-bad")
    expect(toasts()).toHaveLength(0)
    expect(apiRequests(http).some((r) => r.path === REFRESH_PATH)).toBe(false)
  })

  it("keeps a key typed while the save is running", async () => {
    setup()
    let answer: (saved: AgentLLMSaveResponse) => void = () => {}
    const held = new Promise<AgentLLMSaveResponse>((resolve) => (answer = resolve))
    http.route(SAVE_PATH, () => held)
    await typeBase("https://x.test/v1")
    await save()
    await typeKey("sk-late")
    answer(SAVED)

    expect(await screen.findByRole("status")).toHaveTextContent("Reachable")
    expect(screen.getByLabelText("API key")).toHaveValue("sk-late")
  })

  it("toasts a save that failed for another reason", async () => {
    setup()
    http.route(SAVE_PATH, { detail: "boom" }, 500)
    await typeBase("https://x.test/v1")
    await save()

    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(screen.getByLabelText("Base URL")).toHaveValue("https://x.test/v1")
  })

  const HINT =
    "The saved key belongs to the saved URL. Saving clears it, so enter the key for this one."

  it("says that the saved key does not go to a changed URL until a key is typed", async () => {
    setup()
    await typeBase("https://x.test/v1")
    const key = screen.getByLabelText("API key")

    expect(key).toHaveAccessibleDescription(HINT)
    expect(key).not.toHaveAttribute("placeholder", "Saved")
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled()
    expect(screen.getByRole("button", { name: "Test connection" })).toBeEnabled()

    await typeKey("sk-new")
    expect(screen.queryByText(HINT)).not.toBeInTheDocument()
  })

  it.each([
    ["a trailing slash", "https://api.openai.com/v1/", true],
    ["a blank that stands for the saved default", " ", true],
    ["no saved key", "https://x.test/v1", false],
  ])("shows no such hint for %s", async (_label, url, isSet) => {
    setup(MODELS, [
      { ...BASE_FIELD, default: BASE_FIELD.value },
      { ...KEY_FIELD, is_set: isSet },
    ])
    await typeBase(url)

    expect(screen.queryByText(HINT)).not.toBeInTheDocument()
  })

  it("keeps the browser from filling a saved password into the key", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    expect(screen.getByLabelText("API key")).toHaveAttribute("autocomplete", "new-password")
  })

  it("locks the base URL of a key from the environment and names the key's variable", async () => {
    const pin = { locked: true, locked_by: "PYPSA_APP_AGENT_LLM_API_KEY" }
    setup(MODELS, [
      { ...BASE_FIELD, ...pin, source: "default" },
      { ...KEY_FIELD, ...pin, source: "env" },
    ])
    await screen.findByDisplayValue("https://api.openai.com/v1")
    expect(screen.getByLabelText("Base URL")).toBeDisabled()
    expect(screen.getByLabelText("API key")).toBeDisabled()
    expect(
      screen.getByLabelText("Locked while PYPSA_APP_AGENT_LLM_API_KEY is set in the environment"),
    ).toBeInTheDocument()
    expect(
      screen.getByLabelText("Locked: Set by PYPSA_APP_AGENT_LLM_API_KEY in the environment"),
    ).toBeInTheDocument()
  })

  it("follows a base URL written elsewhere without a refetch", async () => {
    const { client } = setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    const before = apiRequests(http).filter((r) => r.path === LIST_PATH).length
    http.route(BASE_PATH, { ...BASE_FIELD, value: "https://other.test/v1", cleared: [] })
    const { result } = renderHook(() => useWriteSetting(), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    })
    await act(() =>
      result.current.mutateAsync({ name: "agent.llm_base_url", value: "https://other.test/v1" }),
    )
    expect(await screen.findByDisplayValue("https://other.test/v1")).toBeInTheDocument()
    expect(apiRequests(http).filter((r) => r.path === LIST_PATH)).toHaveLength(before)
  })
})

describe("AgentModelsPanel catalogue refresh", () => {
  const refreshes = () => apiRequests(http).filter((r) => r.path === REFRESH_PATH)

  it("refreshes once after a save and follows the saved URL", async () => {
    setup()
    http.route(SAVE_PATH, SAVED)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    http.route(LIST_PATH, listing([{ ...BASE_FIELD, value: "https://x.test/v1" }, KEY_FIELD]))
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByDisplayValue("https://x.test/v1")).toBeInTheDocument()
    await waitFor(() => expect(refreshes()).toHaveLength(1))
  })
})

describe("AgentModelsPanel model list", () => {
  const sent = (method: string, path: string) =>
    apiRequests(http).filter((r) => r.method === method && r.path === path)
  const EMPTY: AgentModelsResponse = { models: [], error: null, bootstrap_refusal: null }
  const refreshButton = () => screen.getByRole("button", { name: "Refresh" })

  it("probes nothing when the stored list has models", async () => {
    setup()
    await screen.findByRole("button", { name: "Refresh" })
    await waitFor(() => expect(refreshButton()).toBeEnabled())
    expect(sent("GET", MODELS_PATH)).toHaveLength(1)
    expect(sent("POST", REFRESH_PATH)).toHaveLength(0)
  })

  it("probes once on open when the stored list is empty and shows the answer", async () => {
    setup(EMPTY)
    http.route(REFRESH_PATH, MODELS)
    expect(await screen.findByRole("button", { name: /^openai/ })).toBeInTheDocument()
    expect(sent("POST", REFRESH_PATH)).toHaveLength(1)
  })

  it("probes once when that first probe fails and shows why", async () => {
    setup(EMPTY)
    http.route(REFRESH_PATH, { detail: "probe exploded" }, 500)
    expect(await screen.findByText("probe exploded")).toBeInTheDocument()
    expect(sent("POST", REFRESH_PATH)).toHaveLength(1)
    expect(refreshButton()).toBeEnabled()
  })

  it("probes once per press of Refresh and shows the new listing", async () => {
    setup()
    await screen.findByRole("button", { name: "Refresh" })
    http.route(REFRESH_PATH, {
      ...MODELS,
      models: [{ ...MODELS.models[0]!, id: "google/gemini" }],
    })
    await userEvent.click(refreshButton())
    expect(await screen.findByRole("button", { name: /^google/ })).toBeInTheDocument()
    expect(sent("POST", REFRESH_PATH)).toHaveLength(1)
  })

  it("toasts a failed Refresh and keeps the list", async () => {
    setup()
    await screen.findByRole("button", { name: "Refresh" })
    http.route(REFRESH_PATH, { detail: "boom" }, 500)
    await userEvent.click(refreshButton())
    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(screen.getByRole("button", { name: /^openai/ })).toBeInTheDocument()
  })

  /** A PATCH answers with the stored rows only, and no context length. */
  const storedRows = (...ids: string[]): AgentModelsResponse => ({
    ...EMPTY,
    models: ids.map((id) => ({
      id,
      context_length: null,
      enabled: true,
      available: true,
      priced: true,
      ...PROBE_NONE,
    })),
  })

  it.each([
    [
      "Enable openai/gpt-4o-mini",
      storedRows("openai/gpt-4o", "openai/gpt-4o-mini", "mistral-large"),
      "Disable openai/gpt-4o-mini",
    ],
    ["Disable openai/gpt-4o", storedRows("mistral-large"), "Enable openai/gpt-4o"],
  ])("keeps the other listed models after %s", async (press, answer, flipped) => {
    setup()
    await screen.findByText("openai/gpt-4o-mini")
    http.route(MODELS_PATH, answer)
    await userEvent.click(screen.getByRole("switch", { name: press }))

    expect(await screen.findByRole("switch", { name: flipped })).toBeInTheDocument()
    expect(screen.getByText("openai/gpt-4o-mini")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^anthropic/ })).toBeInTheDocument()
    // The cached context length survives an answer that carries none.
    expect(screen.getAllByText("128k")).toHaveLength(2)
    expect(sent("GET", MODELS_PATH)).toHaveLength(1)
  })
})

describe("AgentModelsPanel test connection", () => {
  const testButton = () => screen.getByRole("button", { name: "Test connection" })

  it("sends the typed URL and key, trimmed, and renders the ok line", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("API key"), " sk-typed ")
    await userEvent.click(testButton())

    expect(await screen.findByRole("status")).toHaveTextContent("Reachable · 12 models listed")
    expect(screen.getByRole("status")).not.toHaveTextContent("gpt-4o")
    expect(screen.getByRole("status")).toHaveClass("text-muted-foreground")
    const post = apiRequests(http).find((r) => r.path === TEST_PATH)
    expect(post?.method).toBe("POST")
    expect(post?.body).toEqual({ base_url: "https://api.openai.com/v1", api_key: "sk-typed" })
  })

  it("omits a blank key", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    await screen.findByRole("status")
    expect(apiRequests(http).find((r) => r.path === TEST_PATH)?.body).toEqual({
      base_url: "https://api.openai.com/v1",
    })
  })

  it.each([
    [0, "Reachable · 0 models listed"],
    [1, "Reachable · 1 model listed"],
  ])("reads a listing of %i as reachable", async (count, line) => {
    setup()
    http.route(TEST_PATH, { ...TEST_OK, model_count: count })
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    expect(await screen.findByRole("status")).toHaveTextContent(line)
    expect(screen.getByRole("status")).toHaveClass("text-muted-foreground")
  })

  it("disables the button while the base URL is blank", async () => {
    setup()
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.clear(screen.getByLabelText("Base URL"))
    expect(testButton()).toBeDisabled()
  })

  it.each([
    [
      {
        ...TEST_OK,
        outcome: "unreachable",
        model_count: null,
        status_code: null,
        message: "timed out",
      },
      "Unreachable: timed out",
    ],
    [
      {
        ...TEST_OK,
        outcome: "key_rejected",
        model_count: null,
        status_code: 401,
        message: "bad key",
      },
      "Key rejected (401): bad key",
    ],
  ] as const)("renders the %# failure line in warning colour", async (result, line) => {
    setup()
    http.route(TEST_PATH, result)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    const status = await screen.findByRole("status")
    expect(status).toHaveTextContent(line)
    expect(status).toHaveClass("text-warning")
  })

  it("clears the line when the URL or the key is edited", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    await screen.findByRole("status")
    await userEvent.type(screen.getByLabelText("Base URL"), "x")
    expect(screen.queryByRole("status")).toBeNull()

    await userEvent.click(testButton())
    await screen.findByRole("status")
    await userEvent.type(screen.getByLabelText("API key"), "k")
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("clears the previous line when a re-test fails at the HTTP layer", async () => {
    setup()
    http.route(TEST_PATH, TEST_OK)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.click(testButton())
    await screen.findByRole("status")

    http.route(TEST_PATH, { detail: "boom" }, 500)
    await userEvent.click(testButton())
    await waitFor(() =>
      expect(apiRequests(http).filter((r) => r.path === TEST_PATH)).toHaveLength(2),
    )
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull())
  })

  it("shows the test result from Save", async () => {
    setup()
    const failing: AgentConnectionTestResult = {
      ...TEST_OK,
      outcome: "key_rejected",
      model_count: null,
      status_code: 403,
      message: "nope",
    }
    const saved: AgentLLMSaveResponse = { ...SAVED, test: failing }
    http.route(SAVE_PATH, saved)
    await screen.findByDisplayValue("https://api.openai.com/v1")
    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByRole("status")).toHaveTextContent("Key rejected (403): nope")
    expect(screen.getByRole("status")).toHaveClass("text-warning")
    expect(screen.getByLabelText("API key")).toHaveValue("")
  })

  it("shows the re-probed badge after a key save", async () => {
    setup()
    let saved = false
    http.route(SAVE_PATH, () => {
      saved = true
      return SAVED
    })
    http.route(REFRESH_PATH, () =>
      saved
        ? withRow("openai/gpt-4o", { probe_status: "ok", probe_checked_at: minutesAgo(0) })
        : MODELS,
    )
    await screen.findByText("openai/gpt-4o")
    expect(screen.queryByText("Verified")).toBeNull()

    await userEvent.type(screen.getByLabelText("API key"), "sk-new")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(await screen.findByText("Verified")).toBeInTheDocument()
  })
})

describe("AgentModelsPanel model table", () => {
  it("groups by prefix, opens groups holding an enabled model, and shows the enabled count", async () => {
    setup()
    await screen.findByText("openai/gpt-4o")

    // Group headers are the only buttons carrying aria-expanded, unlike the star and switch controls inside the rows.
    const headers = screen
      .getAllByRole("button")
      .filter((b) => b.getAttribute("aria-expanded") !== null)
    const headerFor = (text: string) => headers.find((b) => b.textContent === text)

    const unlabelled = headerFor("Other1 enabled")
    expect(unlabelled).toHaveAttribute("aria-expanded", "true")

    const openai = headerFor("openai1 enabled")
    expect(openai).toHaveAttribute("aria-expanded", "true")

    const anthropic = headerFor("anthropic0 enabled")
    expect(anthropic).toHaveAttribute("aria-expanded", "false")

    expect(screen.queryByText("anthropic/claude-3")).toBeNull()
    expect(screen.getByText("openai/gpt-4o-mini")).toBeInTheDocument()
    expect(screen.getByText("mistral-large")).toBeInTheDocument()
  })

  it("badges an unlisted row, no unprobed one, and formats context length, or a dash when null", async () => {
    setup()
    await screen.findByText("openai/gpt-4o")
    expect(screen.queryByText("Verified")).toBeNull()
    expect(screen.queryByText("Refused")).toBeNull()
    expect(screen.getByText("Unlisted")).toBeInTheDocument()
    expect(screen.getAllByText("128k").length).toBeGreaterThan(0)
    expect(screen.getByText("–")).toBeInTheDocument()
  })

  it("badges a verified model with when it was checked", async () => {
    setup(withRow("openai/gpt-4o", { probe_status: "ok", probe_checked_at: minutesAgo(5) }))
    await screen.findByText("openai/gpt-4o")
    expect(screen.getByText("Verified")).toBeInTheDocument()
    expect(screen.getByText("checked 5 min ago")).toBeInTheDocument()
  })

  it("badges a refused model with its message and check time", async () => {
    setup(
      withRow("mistral-large", {
        probe_status: "refused",
        probe_message: "model not found",
        probe_checked_at: minutesAgo(2),
      }),
    )
    await screen.findByText("mistral-large")
    expect(screen.getByText("Refused")).toBeInTheDocument()
    expect(screen.getByText("model not found")).toBeInTheDocument()
    expect(screen.getByText("checked 2 min ago")).toBeInTheDocument()
  })

  it("adds a typed model id the endpoint does not list, then clears the field", async () => {
    setup()
    await screen.findByText("openai/gpt-4o")
    const field = screen.getByLabelText("Add model id")
    expect(field).toHaveAttribute("placeholder", "gpt-4o-mini")
    expect(
      screen.getByText("For a model the endpoint serves without listing it."),
    ).toBeInTheDocument()
    const add = screen.getByRole("button", { name: "Enable model" })
    expect(add).toBeDisabled()

    await userEvent.type(field, "  gpt-5.6-sol ")
    await userEvent.click(add)

    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
    expect(apiRequests(http).find((r) => r.method === "PATCH")?.body).toEqual({
      id: "gpt-5.6-sol",
      enabled: true,
    })
    await waitFor(() => expect(field).toHaveValue(""))
  })

  it("adds on Enter and never from the search box", async () => {
    setup()
    await screen.findByText("openai/gpt-4o")
    await userEvent.type(screen.getByLabelText("Search models"), "gpt-5.6-sol")
    expect(screen.queryByRole("button", { name: /^Enable gpt-5/ })).toBeNull()
    expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(false)

    await userEvent.type(screen.getByLabelText("Add model id"), "gpt-5.6-sol{Enter}")
    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
  })

  it("shows the bootstrap refusal while no model is enabled", async () => {
    setup({
      error: null,
      models: MODELS.models.map((m) => ({ ...m, enabled: false })),
      bootstrap_refusal: { message: "model_not_found: gpt-4o", checked_at: minutesAgo(3) },
    })
    expect(await screen.findByText("No model enabled yet")).toBeInTheDocument()
    expect(screen.getByText(/model_not_found: gpt-4o/)).toBeInTheDocument()
    expect(screen.getByText(/checked 3 minutes ago/)).toBeInTheDocument()
  })

  it("shows no notice when a model is enabled, even with a stale refusal", async () => {
    setup({ ...MODELS, bootstrap_refusal: { message: "old refusal", checked_at: minutesAgo(3) } })
    await screen.findByText("openai/gpt-4o")
    expect(screen.queryByText("No model enabled yet")).toBeNull()
  })

  it("renders the inline error when the catalogue reports one", async () => {
    setup({ ...MODELS, error: "Could not reach the endpoint" })
    expect(await screen.findByText("Could not reach the endpoint")).toBeInTheDocument()
  })

  it("sends enabled in the PATCH body when a switch is toggled", async () => {
    setup()
    await screen.findByText("openai/gpt-4o-mini")
    const toggle = screen.getByRole("switch", { name: "Enable openai/gpt-4o-mini" })
    await userEvent.click(toggle)

    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "PATCH")).toBe(true))
    const patch = apiRequests(http).find((r) => r.method === "PATCH")
    expect(patch?.body).toEqual({ id: "openai/gpt-4o-mini", enabled: true })
  })

  it("hides disabled rows behind the Enabled filter", async () => {
    setup()
    await screen.findByText("openai/gpt-4o-mini")
    await userEvent.click(screen.getByRole("button", { name: "Enabled" }))
    expect(screen.queryByText("openai/gpt-4o-mini")).toBeNull()
    expect(screen.getByText("openai/gpt-4o")).toBeInTheDocument()
  })

  it("keeps a group open after the PATCH answer reports its last enabled model disabled", async () => {
    setup()
    await screen.findByText("mistral-large")

    const headerFor = (text: string) =>
      screen
        .getAllByRole("button")
        .filter((b) => b.getAttribute("aria-expanded") !== null)
        .find((b) => b.textContent === text)
    expect(headerFor("Other1 enabled")).toHaveAttribute("aria-expanded", "true")

    // The PATCH shares the list's path, so this stub answers it with the unlabelled group's only enabled model disabled.
    http.route(MODELS_PATH, {
      ...MODELS,
      models: MODELS.models.map((m) => (m.id === "mistral-large" ? { ...m, enabled: false } : m)),
    })
    const toggle = screen.getByRole("switch", { name: "Disable mistral-large" })
    await userEvent.click(toggle)

    await screen.findByRole("switch", { name: "Enable mistral-large" })
    expect(headerFor("Other0 enabled")).toHaveAttribute("aria-expanded", "true")
  })

  it("narrows by id substring and opens every matching group", async () => {
    setup()
    await screen.findByText("openai/gpt-4o")
    // The anthropic group starts collapsed, so a search matching it must force it open.
    await userEvent.type(screen.getByLabelText("Search models"), "claude")
    expect(await screen.findByText("anthropic/claude-3")).toBeInTheDocument()
    expect(screen.queryByText("openai/gpt-4o", { exact: true })).toBeNull()
  })
})

describe("AgentModelsPanel tiers", () => {
  const TIERS_PATH = `${LIST_PATH}/agent.model_tiers`
  const TIERS_FIELD = field("agent.model_tiers", {
    control: "json",
    value: { fast: "mistral-large", standard: "openai/gpt-4o" },
    is_set: true,
    source: "override",
  })

  it("shows the current tier mapping and no star control", async () => {
    setup(MODELS, [BASE_FIELD, KEY_FIELD, TIERS_FIELD])
    await screen.findByRole("combobox", { name: "Fast" })

    expect(screen.getByRole("combobox", { name: "Fast" })).toHaveTextContent("mistral-large")
    expect(screen.getByRole("combobox", { name: "Standard" })).toHaveTextContent("openai/gpt-4o")
    expect(screen.getByRole("combobox", { name: "Frontier" })).toHaveTextContent(
      "First catalogue model",
    )
    expect(screen.queryByRole("button", { name: /default/i })).toBeNull()
  })

  it("sends the whole map when a tier is chosen", async () => {
    setup(MODELS, [BASE_FIELD, KEY_FIELD, TIERS_FIELD])
    http.route(TIERS_PATH, { ...TIERS_FIELD, cleared: [] })
    await screen.findByRole("combobox", { name: "Fast" })

    await userEvent.click(screen.getByRole("combobox", { name: "Frontier" }))
    await userEvent.click(await screen.findByRole("option", { name: "openai/gpt-4o" }))

    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]?.path).toBe(TIERS_PATH)
    expect(puts()[0]?.body).toEqual({
      value: { fast: "mistral-large", standard: "openai/gpt-4o", frontier: "openai/gpt-4o" },
    })
  })

  it("drops a tier from the map when it is set back to unmapped", async () => {
    setup(MODELS, [BASE_FIELD, KEY_FIELD, TIERS_FIELD])
    http.route(TIERS_PATH, { ...TIERS_FIELD, cleared: [] })
    await screen.findByRole("combobox", { name: "Fast" })

    await userEvent.click(screen.getByRole("combobox", { name: "Fast" }))
    await userEvent.click(await screen.findByRole("option", { name: "First catalogue model" }))

    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]?.body).toEqual({ value: { standard: "openai/gpt-4o" } })
  })

  it("disables the tier selects while the tier setting is not loaded", async () => {
    setup(MODELS, [BASE_FIELD, KEY_FIELD])
    await screen.findByRole("combobox", { name: "Fast" })

    for (const name of ["Fast", "Standard", "Frontier"]) {
      expect(screen.getByRole("combobox", { name })).toBeDisabled()
    }
  })

  it("only offers enabled models", async () => {
    setup(MODELS, [BASE_FIELD, KEY_FIELD, TIERS_FIELD])
    await screen.findByRole("combobox", { name: "Fast" })
    await userEvent.click(screen.getByRole("combobox", { name: "Frontier" }))

    expect(await screen.findByRole("option", { name: "mistral-large" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "anthropic/claude-3" })).toBeNull()
  })

  it("toasts the server message when a disable is refused because a tier maps to it", async () => {
    setup(MODELS, [BASE_FIELD, KEY_FIELD, TIERS_FIELD])
    await screen.findByRole("combobox", { name: "Fast" })

    http.reply({ detail: "Remap tier standard before disabling this model" }, 422)
    await userEvent.click(screen.getByRole("switch", { name: "Disable openai/gpt-4o" }))

    await waitFor(() =>
      expect(toasts()).toContainEqual({
        kind: "error",
        message: "Remap tier standard before disabling this model",
      }),
    )
  })
})

describe("AgentModelsPanel price mark", () => {
  const UNPRICED: AgentModelsResponse = {
    ...MODELS,
    models: MODELS.models.map((m) => ({ ...m, priced: !m.id.startsWith("openai/") })),
  }

  it("marks every unpriced model, allowed or not, while budgets are on", async () => {
    routeAuth(http, { version: { billing: true } })
    setup(UNPRICED)
    await screen.findByText("openai/gpt-4o")
    // The two openai rows of the open group, not the priced mistral one.
    await waitFor(() => expect(screen.getAllByText("No price")).toHaveLength(2))
    expect(screen.getByText("mistral-large")).toBeInTheDocument()
  })

  it("shows no mark with budgets off", async () => {
    routeAuth(http, { version: { billing: false } })
    setup(UNPRICED)
    await screen.findByText("openai/gpt-4o")
    expect(screen.queryByText("No price")).not.toBeInTheDocument()
  })

  it("explains the mark on keyboard focus", async () => {
    routeAuth(http, { version: { billing: true } })
    setup(UNPRICED)
    const allowed = await screen.findByRole("switch", { name: "Disable openai/gpt-4o" })
    await screen.findAllByText("No price")
    act(() => allowed.focus())
    await userEvent.tab()
    expect(await screen.findByText("Use is counted and costs nothing.")).toBeInTheDocument()
  })
})
