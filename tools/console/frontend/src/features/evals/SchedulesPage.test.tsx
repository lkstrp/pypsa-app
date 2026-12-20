import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { BatchDetail, Schedule } from "@/lib/api/client"
import { SchedulesPage } from "./SchedulesPage"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const SCHEDULE: Schedule = {
  id: 3,
  name: "nightly",
  schedule: "0 2 * * *",
  kinds: "study",
  tier: "smoke",
  only_names: null,
  trials: 5,
  until: "bundle",
  reuse: true,
  aa: false,
  token_cap: 1000,
  eur_cap: 2.5,
  enabled: false,
  last_batch: "b1",
  last_state: "finished",
} as Schedule

const BATCH = {
  batch: "b1",
  state: "finished",
  numbers: { tiers: [], gate: { inert: false, passing: 4, cases: 5, failed: true } },
} as unknown as BatchDetail

const BODY = {
  name: "nightly",
  schedule: "0 2 * * *",
  kinds: "study",
  tier: "smoke",
  only_names: null,
  trials: 5,
  until: "bundle",
  reuse: true,
  aa: false,
  token_cap: 1000,
  eur_cap: 2.5,
  enabled: false,
}

function renderPage(client = testQueryClient()) {
  const Wrapper = wrapper(client, ["/evals/schedules"])
  render(
    <Wrapper>
      <SchedulesPage />
    </Wrapper>,
  )
}

const writes = () => http.requests.filter((r) => r.method !== "GET")

describe("SchedulesPage", () => {
  it("shows a loading state", async () => {
    http.route("/api/schedules", [])
    http.route("/api/batches", [])
    renderPage()
    expect(screen.getByRole("status")).toBeInTheDocument()
    await screen.findByText(/no schedules/i)
  })

  it("shows an empty message", async () => {
    http.route("/api/schedules", [])
    http.route("/api/batches", [])
    renderPage()
    expect(await screen.findByText(/no schedules/i)).toBeInTheDocument()
  })

  it("shows the error state and retries", async () => {
    http.route("/api/schedules", { detail: "boom" }, 500)
    http.route("/api/batches", [])
    renderPage()
    expect(await screen.findByRole("alert")).toHaveTextContent("boom")
    await userEvent.click(screen.getByRole("button", { name: "Retry" }))
    await waitFor(() => expect(http.requests.filter((r) => r.path === "/api/schedules")).toHaveLength(2))
  })

  it("keeps the loaded table when a refetch fails", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches/b1", BATCH)
    const client = testQueryClient()
    renderPage(client)
    await screen.findByTestId("schedule-3")
    http.route("/api/schedules", { detail: "boom" }, 500)
    await refetchAll(client)
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.getByTestId("schedule-3")).toBeInTheDocument()
  })

  it("shows a failed last-batch request instead of a blank verdict", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches/b1", { detail: "batch down" }, 500)
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    expect(await within(row).findByRole("alert")).toHaveTextContent("batch down")
  })

  it("renders a row with its columns, last batch and verdict", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches/b1", BATCH)
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    expect(within(row).getByText("nightly")).toBeInTheDocument()
    expect(within(row).getByText("0 2 * * *")).toBeInTheDocument()
    expect(within(row).getByText(/study/)).toBeInTheDocument()
    expect(within(row).getByText(/smoke/)).toBeInTheDocument()
    expect(within(row).getByText("bundle")).toBeInTheDocument()
    expect(within(row).getByText(/1000/)).toBeInTheDocument()
    expect(within(row).getByText(/€2.50/)).toBeInTheDocument()
    expect(within(row).getByRole("link", { name: "b1" })).toHaveAttribute("href", "/evals/batches/b1")
    expect(within(row).getByText("Finished")).toBeInTheDocument()
    expect(await within(row).findByText("Gate failed")).toBeInTheDocument()
  })

  it("shows the k from settings as the trial count of a schedule without its own", async () => {
    http.route("/api/schedules", [{ ...SCHEDULE, trials: null }])
    http.route("/api/batches", [])
    http.route("/api/settings", { k: 7, idle_hours: 24 })
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    expect(await within(row).findByText("7")).toBeInTheDocument()
    expect(within(row).queryByText("k")).not.toBeInTheDocument()
  })

  it("reads the verdict from the last batch itself, however old it is", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches/b1", BATCH)
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    expect(await within(row).findByText("Gate failed")).toBeInTheDocument()
    expect(http.requests.some((r) => r.path === "/api/batches")).toBe(false)
  })

  it("shows a dash for the verdict when the last batch has no gate", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches/b1", { ...BATCH, numbers: null })
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/batches/b1")).toBe(true))
    expect(await within(row).findByText("—")).toBeInTheDocument()
  })

  it("creates a schedule", async () => {
    http.route("/api/schedules", [])
    http.route("/api/batches", [])
    renderPage()
    await screen.findByText(/no schedules/i)
    await userEvent.click(screen.getByRole("button", { name: "Create schedule" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.type(within(dialog).getByLabelText("Name"), "weekly")
    await userEvent.type(within(dialog).getByLabelText(/^Schedule/), "0 3 * * 1")
    await userEvent.type(within(dialog).getByLabelText(/^Trials/), "4")
    await userEvent.type(within(dialog).getByLabelText(/Token cap/), "500")
    await userEvent.type(within(dialog).getByLabelText(/EUR cap/), "1.5")
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }))
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]).toMatchObject({
      method: "POST",
      path: "/api/schedules",
      body: {
        name: "weekly",
        schedule: "0 3 * * 1",
        kinds: null,
        tier: null,
        only_names: null,
        trials: 4,
        until: "bundle",
        reuse: true,
        aa: false,
        token_cap: 500,
        eur_cap: 1.5,
        enabled: false,
      },
    })
  })

  it("edits a schedule", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches", [])
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    await userEvent.click(within(row).getByRole("button", { name: "Edit" }))
    const dialog = await screen.findByRole("dialog")
    const name = within(dialog).getByLabelText("Name")
    await userEvent.clear(name)
    await userEvent.type(name, "renamed")
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }))
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]).toMatchObject({ method: "PUT", path: "/api/schedules/3", body: { ...BODY, name: "renamed" } })
  })

  it("requires the cron field and does not submit it empty", async () => {
    http.route("/api/schedules", [])
    http.route("/api/batches", [])
    renderPage()
    await screen.findByText(/no schedules/i)
    await userEvent.click(screen.getByRole("button", { name: "Create schedule" }))
    const dialog = await screen.findByRole("dialog")
    expect(within(dialog).getByLabelText(/^Schedule/)).toBeRequired()
    await userEvent.type(within(dialog).getByLabelText("Name"), "weekly")
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }))
    expect(http.requests.filter((r) => r.method === "POST")).toHaveLength(0)
  })

  it("shows a 422 cron message on the field", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches", [])
    http.route("/api/schedules/3", { detail: "cron needs 5 fields, got 2" }, 422)
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    await userEvent.click(within(row).getByRole("button", { name: "Edit" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }))
    const field = within(dialog).getByLabelText(/^Schedule/)
    await waitFor(() => expect(field).toHaveAccessibleDescription(/cron needs 5 fields/))
    expect(field).toHaveAttribute("aria-invalid", "true")
    expect(screen.getByRole("dialog")).toBeInTheDocument()
  })

  it("toggles enabled with the full body", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches", [])
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    await userEvent.click(within(row).getByRole("switch", { name: /enabled/i }))
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]).toMatchObject({ method: "PUT", path: "/api/schedules/3", body: { ...BODY, enabled: true } })
  })

  it("runs now and links to the new batch", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches", [])
    http.route("/api/schedules/3/run", { ...BATCH, batch: "new1", state: "queued" })
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    await userEvent.click(within(row).getByRole("button", { name: "Run now" }))
    const link = await screen.findByRole("link", { name: "new1" })
    expect(link).toHaveAttribute("href", "/evals/batches/new1")
    expect(writes()[0]).toMatchObject({ method: "POST", path: "/api/schedules/3/run" })
  })

  it("deletes behind a confirm", async () => {
    http.route("/api/schedules", [SCHEDULE])
    http.route("/api/batches", [])
    http.route("/api/schedules/3", null, 204)
    renderPage()
    const row = await screen.findByTestId("schedule-3")
    await userEvent.click(within(row).getByRole("button", { name: "Edit" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }))
    expect(writes()).toHaveLength(0)
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm delete" }))
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]).toMatchObject({ method: "DELETE", path: "/api/schedules/3" })
  })
})
