import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { BatchSummary, Schedule } from "@/lib/api/client"
import { BatchesPage } from "./BatchesPage"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const SPEND = { cost_eur: 1.5 } as unknown as NonNullable<BatchSummary["numbers"]>["spend"]

const BATCH: BatchSummary = {
  batch: "b1",
  schedule_id: 1,
  state: "finished",
  reason: null,
  exit_code: 0,
  stderr_tail: null,
  aa: false,
  queued_at: null,
  started_at: "2026-03-01T10:00:00Z",
  finished_at: "2026-03-01T11:00:00Z",
  manifest: null,
  trigger: "schedule",
  schedule_name: "nightly",
  app_commit: "abcdef1234567890",
  models: {},
  numbers: {
    tiers: [
      {
        tier: "smoke",
        trials: 10,
        counted: 7,
        passed: 8,
        pass_rate: 0.8,
        interval: [0.55, 0.93],
        pass_k: 0.6,
        pass_k_cases: 5,
        uncounted: { "sim-error": 2, infra: 1 },
      },
    ],
    gate: { inert: false, passing: 4, cases: 5, failed: false },
    aa: null,
    spend: SPEND,
  },
  change: {
    against: "b0",
    tiers: [{ tier: "smoke", before: 0.7, after: 0.8, diff: 0.1 }],
    recovered: 1,
    now_failing: 0,
  },
  progress: null,
}

const SCHEDULE = (id: number, name: string): Schedule =>
  ({ id, name, enabled: true, aa: false, until: "bundle", reuse: true }) as Schedule

function renderPage(client = testQueryClient()) {
  const Wrapper = wrapper(client, ["/evals/batches"])
  render(
    <Wrapper>
      <Routes>
        <Route path="/evals/batches" element={<BatchesPage />} />
        <Route path="/evals/batches/:batch" element={<p>batch page</p>} />
      </Routes>
    </Wrapper>,
  )
}

describe("BatchesPage", () => {
  it("shows a loading state until the batches arrive", async () => {
    http.route("/api/batches", [])
    renderPage()
    expect(screen.getByRole("status")).toBeInTheDocument()
    await screen.findByText(/no batches/i)
  })

  it("shows an empty message when there are no batches", async () => {
    http.route("/api/batches", [])
    renderPage()
    expect(await screen.findByText(/no batches/i)).toBeInTheDocument()
  })

  it("shows the error state and retries", async () => {
    http.route("/api/batches", { detail: "boom" }, 500)
    renderPage()
    expect(await screen.findByRole("alert")).toHaveTextContent("boom")
    await userEvent.click(screen.getByRole("button", { name: "Retry" }))
    await waitFor(() => expect(http.requests.filter((r) => r.path === "/api/batches")).toHaveLength(2))
  })

  it("keeps the loaded table when a poll fails", async () => {
    http.route("/api/batches", [])
    const client = testQueryClient()
    renderPage(client)
    await screen.findByText(/no batches/i)
    http.route("/api/batches", { detail: "boom" }, 500)
    await refetchAll(client)
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.getByText(/no batches/i)).toBeInTheDocument()
  })

  it("asks for the newest 100 batches", async () => {
    http.route("/api/batches", [])
    renderPage()
    await screen.findByText(/no batches/i)
    expect(new URL(http.requests.find((r) => r.path === "/api/batches")!.url).searchParams.get("limit")).toBe("100")
  })

  it("renders a row with its numbers", async () => {
    http.route("/api/batches", [BATCH])
    renderPage()
    const row = await screen.findByTestId("batch-b1")
    expect(within(row).getByRole("link", { name: "b1" })).toHaveAttribute("href", "/evals/batches/b1")
    expect(within(row).getByText(/nightly/)).toBeInTheDocument()
    expect(within(row).getByText(/schedule/)).toBeInTheDocument()
    expect(within(row).getByText("abcdef1")).toBeInTheDocument()
    expect(within(row).getByText("80%")).toBeInTheDocument()
    expect(within(row).getByText(/55.*93%/)).toBeInTheDocument()
    expect(within(row).getByText("60%")).toBeInTheDocument()
    expect(within(row).getByText("+10 pts")).toBeInTheDocument()
    expect(within(row).getByText("3")).toBeInTheDocument()
    expect(within(row).getByText("€1.50")).toBeInTheDocument()
    expect(within(row).getByText("Finished")).toBeInTheDocument()
    expect(within(row).getByText("2026-03-01 11:00:00")).toBeInTheDocument()
    expect(within(row).queryByText("A/A")).not.toBeInTheDocument()
  })

  it("badges an A/A batch", async () => {
    http.route("/api/batches", [{ ...BATCH, aa: true }])
    renderPage()
    const row = await screen.findByTestId("batch-b1")
    expect(within(row).getByText("A/A")).toBeInTheDocument()
  })

  it("shows progress for a running batch", async () => {
    http.route("/api/batches", [
      { ...BATCH, batch: "b2", state: "running", numbers: null, change: null, progress: { recorded: 3, planned: 12 } },
    ])
    renderPage()
    const row = await screen.findByTestId("batch-b2")
    const bar = within(row).getByRole("progressbar") as HTMLProgressElement
    expect([bar.value, bar.max]).toEqual([3, 12])
  })

  it("links to the schedules page from the dialog when there are none", async () => {
    http.route("/api/batches", [])
    http.route("/api/schedules", [])
    renderPage()
    await screen.findByText(/no batches/i)
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }))
    const dialog = await screen.findByRole("dialog")
    expect(await within(dialog).findByRole("link", { name: /schedules/i })).toHaveAttribute(
      "href",
      "/evals/schedules",
    )
  })

  it("runs the chosen schedule and navigates to the returned batch", async () => {
    http.route("/api/batches", [])
    http.route("/api/schedules", [SCHEDULE(1, "nightly"), SCHEDULE(2, "hourly")])
    http.route("/api/schedules/2/run", { ...BATCH, batch: "new1", state: "queued" })
    renderPage()
    await screen.findByText(/no batches/i)
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.selectOptions(await within(dialog).findByRole("combobox"), "hourly")
    await userEvent.click(within(dialog).getByRole("button", { name: "Run" }))
    expect(await screen.findByText("batch page")).toBeInTheDocument()
    const run = http.requests.find((r) => r.method === "POST")
    expect(run?.path).toBe("/api/schedules/2/run")
  })

  it("shows the error when the run fails and stays on the page", async () => {
    http.route("/api/batches", [])
    http.route("/api/schedules", [SCHEDULE(1, "nightly")])
    http.route("/api/schedules/1/run", { detail: "already running" }, 409)
    renderPage()
    await screen.findByText(/no batches/i)
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }))
    const dialog = await screen.findByRole("dialog")
    await within(dialog).findByRole("option", { name: "nightly" })
    await userEvent.click(within(dialog).getByRole("button", { name: "Run" }))
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("already running")
    expect(screen.queryByText("batch page")).not.toBeInTheDocument()
  })
})
