/** Seam test for the Schedules page over the query harness. */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { components } from "@/lib/api/schema"
import { SchedulesPage } from "./SchedulesPage"

type Schedule = components["schemas"]["Schedule"]
type BatchRow = components["schemas"]["BatchRow"]
type BatchSummary = components["schemas"]["BatchSummary"]
type Settings = components["schemas"]["SettingsOut"]

const SCHEDULE: Schedule = {
  id: 1,
  name: "regression nightly",
  schedule: "0 2 * * *",
  kinds: null,
  tier: "regression",
  only_names: null,
  trials: null,
  until: "bundle",
  reuse: true,
  aa: false,
  token_cap: null,
  eur_cap: 5,
  enabled: false,
  last_batch: "b-old",
  last_state: "finished",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const SCHEDULE_2: Schedule = {
  ...SCHEDULE,
  id: 2,
  name: "capability weekly",
  schedule: "0 3 * * 0",
  tier: "capability",
  trials: 1,
  eur_cap: null,
  last_batch: null,
  last_state: null,
}

function batch(id: string, state: BatchRow["state"]): BatchRow {
  return {
    batch: id,
    schedule_id: 1,
    state,
    reason: null,
    exit_code: null,
    stderr_tail: null,
    aa: false,
    queued_at: "2026-01-01T00:00:00Z",
    started_at: "2026-01-01T00:00:00Z",
    finished_at: null,
    manifest: null,
  }
}

function summary(id: string, state: BatchRow["state"]): BatchSummary {
  return {
    ...batch(id, state),
    started_at: "2026-01-01T00:00:00Z",
    trigger: "schedule",
    schedule_name: null,
    app_commit: null,
    models: {},
    numbers: null,
    change: null,
    progress: null,
  }
}

const SETTINGS: Settings = {
  k: 3,
  threshold: 0.9,
  retention_days: 30,
  prices: {
    "claude-sonnet-4-5": { input: 3, output: 15, cache_read: 0.3, cache_write: 3.75 },
    "claude-opus-4-5": null,
  },
  price_roles: { "claude-sonnet-4-5": ["sim"], "claude-opus-4-5": ["judge"] },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/schedules", [SCHEDULE, SCHEDULE_2])
  http.route("/api/batches", [summary("b-q", "queued"), summary("b-r", "running"), summary("b-f", "finished")])
  http.route("/api/settings", SETTINGS)
})

function renderPage() {
  const Wrapper = wrapper(testQueryClient(), ["/schedules"])
  render(
    <Wrapper>
      <SchedulesPage />
    </Wrapper>,
  )
}

describe("SchedulesPage", () => {
  it("lists the seeded schedules with their last batch and state", async () => {
    renderPage()
    const table = await screen.findByRole("region", { name: "Schedules" })
    const row = (await within(table).findByText("regression nightly")).closest("tr")!
    expect(within(row).getByText("0 2 * * *")).toBeInTheDocument()
    expect(within(row).getByText("b-old")).toBeInTheDocument()
    expect(within(row).getByText("finished")).toBeInTheDocument()
    expect(within(table).getByText("capability weekly")).toBeInTheDocument()
  })

  it("sends a PUT with enabled when the toggle is clicked", async () => {
    http.route("/api/schedules/1", { ...SCHEDULE, enabled: true })
    renderPage()
    await userEvent.click(await screen.findByRole("switch", { name: "Enable regression nightly" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")!
    expect(put.path).toBe("/api/schedules/1")
    expect(put.body).toMatchObject({ name: "regression nightly", enabled: true })
  })

  it("posts run now and shows the queued row", async () => {
    http.route("/api/schedules/1/run", batch("b-new", "queued"), 202)
    renderPage()
    const button = await screen.findByRole("button", { name: "Run regression nightly now" })
    // The batch list the post invalidates now includes the new row.
    http.route("/api/batches", [summary("b-new", "queued")])
    await userEvent.click(button)
    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === "/api/schedules/1/run")).toBe(true),
    )
    expect(await screen.findByText("b-new")).toBeInTheDocument()
  })

  it("offers cancel on queued and running batches only", async () => {
    renderPage()
    await screen.findByText("b-q")
    expect(screen.getByRole("button", { name: "Cancel batch b-q" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Cancel batch b-r" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Cancel batch b-f" })).not.toBeInTheDocument()
  })

  it("shows exactly the sim and judge price rows and no add or remove control", async () => {
    renderPage()
    await screen.findByLabelText("claude-sonnet-4-5 output")
    expect(screen.getByText("Sim")).toBeInTheDocument()
    expect(screen.getByText("Judge")).toBeInTheDocument()
    expect(screen.getAllByLabelText(/ (input|output|cache-read|cache-write)$/)).toHaveLength(8)
    expect(screen.queryByLabelText("New model name")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /add model|remove/i })).not.toBeInTheDocument()
  })

  it("labels one shared row with both roles", async () => {
    http.route("/api/settings", { ...SETTINGS, prices: { m: null }, price_roles: { m: ["sim", "judge"] } })
    renderPage()
    await screen.findByLabelText("m output")
    expect(screen.getByText("Sim and judge")).toBeInTheDocument()
    expect(screen.getAllByLabelText(/^m /)).toHaveLength(4)
  })

  it("PUTs the price table when the settings are saved", async () => {
    http.route("/api/settings", SETTINGS)
    renderPage()
    const input = await screen.findByLabelText("claude-sonnet-4-5 output")
    await userEvent.clear(input)
    await userEvent.type(input, "20")
    for (const field of ["input", "output", "cache-read", "cache-write"]) {
      await userEvent.type(screen.getByLabelText(`claude-opus-4-5 ${field}`), "1")
    }
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    const put = http.requests.find((r) => r.method === "PUT")!
    expect(put.path).toBe("/api/settings")
    expect(put.body).toEqual({
      k: 3,
      threshold: 0.9,
      retention_days: 30,
      prices: {
        "claude-sonnet-4-5": { input: 3, output: 20, cache_read: 0.3, cache_write: 3.75 },
        "claude-opus-4-5": { input: 1, output: 1, cache_read: 1, cache_write: 1 },
      },
    })
  })

  it("refetches the schedule rows after a batch is cancelled", async () => {
    http.route("/api/batches/b-q/cancel", batch("b-q", "cancelled" as BatchRow["state"]))
    renderPage()
    await userEvent.click(await screen.findByRole("button", { name: "Cancel batch b-q" }))
    const posted = http.requests.findIndex((r) => r.method === "POST" && r.path === "/api/batches/b-q/cancel")
    await waitFor(() =>
      expect(http.requests.slice(posted).some((r) => r.method === "GET" && r.path === "/api/schedules")).toBe(true),
    )
  })

  it("shows the error when the batch list fails to load", async () => {
    http.route("/api/batches", { detail: "batches broke" }, 500)
    renderPage()
    expect(await screen.findByText("batches broke")).toBeInTheDocument()
    expect(screen.queryByText("Loading batches…")).not.toBeInTheDocument()
  })

  it("saves k and threshold with an untouched empty price row as null", async () => {
    http.route("/api/settings", SETTINGS)
    renderPage()
    const k = await screen.findByLabelText(/^k /)
    await userEvent.clear(k)
    await userEvent.type(k, "5")
    await userEvent.clear(screen.getByLabelText(/Retention/))
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
    expect(http.requests.find((r) => r.method === "PUT")!.body).toEqual({
      k: 5,
      threshold: 0.9,
      retention_days: null,
      prices: {
        "claude-sonnet-4-5": { input: 3, output: 15, cache_read: 0.3, cache_write: 3.75 },
        "claude-opus-4-5": null,
      },
    })
  })

  it("blocks saving while a price row is partly filled", async () => {
    renderPage()
    const input = await screen.findByLabelText("claude-sonnet-4-5 output")
    await userEvent.type(screen.getByLabelText("claude-opus-4-5 input"), "1")
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    expect(await screen.findByText(/price/i, { selector: "[role=alert]" })).toBeInTheDocument()
    expect(http.requests.some((r) => r.method === "PUT")).toBe(false)
    for (const field of ["output", "cache-read", "cache-write"]) {
      await userEvent.type(screen.getByLabelText(`claude-opus-4-5 ${field}`), "1")
    }
    await userEvent.clear(input)
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    expect(http.requests.some((r) => r.method === "PUT")).toBe(false)
    await userEvent.type(input, "20")
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PUT")).toBe(true))
  })
})
