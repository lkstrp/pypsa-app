/** The outputs tab: the files a run produced, by stage. */
import { act, screen, within } from "@testing-library/react"
import { apiRequests } from "@/test/query-harness"
import { afterEach, describe, expect, it, vi } from "vitest"
import {
  PROJECT_ID,
  RUN_ID,
  http,
  loaded,
  setup,
  installRunPageLifecycle,
} from "../RunPage.test.fixtures"

installRunPageLifecycle()

const job = (
  id: number,
  rule: string,
  upstream: number[],
  inputs: string[],
  outputs: string[],
) => ({
  snakemake_job_id: id,
  rule,
  status: "COMPLETED",
  wildcards: {},
  upstream,
  inputs,
  outputs,
})

const JOBS = {
  jobs: [
    job(1, "prepare", [], [], ["results/mid.nc", "results/prep.csv"]),
    job(2, "solve", [1], ["results/mid.nc"], ["results/solved.csv", "results/base.record"]),
  ],
  rules: [],
  rulegraph: null,
}

function routeAll() {
  http.route(`/api/v1/runs/${RUN_ID}/jobs`, () => JOBS)
  http.route(`/api/v1/projects/${PROJECT_ID}/networks`, {
    data: [
      {
        path: "results/base.record",
        name: "Base",
        state: "ready",
        origin: "workflow",
        run_id: RUN_ID,
        version: "v1",
      },
    ],
  })
  http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, { path: "", entries: [], stale: false })
}

async function openOutputs() {
  const { default: userEvent } = await import("@testing-library/user-event")
  setup({ runOverrides: { status: "COMPLETED" } })
  routeAll()
  await loaded()
  await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
  return userEvent
}

describe("RunPage outputs tab", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it.each([
    [false, true],
    [true, false],
  ])("with published %s, keeps polling the jobs listing: %s", async (published, polls) => {
    const { default: userEvent } = await import("@testing-library/user-event")
    vi.useFakeTimers({ shouldAdvanceTime: true })
    setup({ runOverrides: { status: "COMPLETED", published } })
    routeAll()
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    await screen.findAllByRole("heading", { level: 3 })
    const jobsRequests = () =>
      apiRequests(http).filter((r) => r.path === `/api/v1/runs/${RUN_ID}/jobs`)
    const before = jobsRequests().length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5500)
    })
    if (polls) expect(jobsRequests().length).toBeGreaterThan(before)
    else expect(jobsRequests().length).toBe(before)
  })

  it("omits files a later job consumed and shows the last stage first", async () => {
    await openOutputs()
    const headings = await screen.findAllByRole("heading", { level: 3 })
    expect(headings.map((h) => h.textContent)).toEqual(["solve", "prepare"])
    expect(screen.queryByText("mid.nc")).not.toBeInTheDocument()
    expect(screen.getByText("prep.csv")).toBeInTheDocument()
  })

  it("leads a stage with its networks", async () => {
    await openOutputs()
    const stage = (await screen.findByRole("heading", { name: "solve" })).closest("section")!
    const names = within(stage)
      .getAllByText(/^(base\.record|solved\.csv)$/)
      .map((n) => n.textContent)
    expect(names).toEqual(["base.record", "solved.csv"])
  })

  it("opens the producer's sheet from the job chip", async () => {
    const userEvent = await openOutputs()
    const stage = (await screen.findByRole("heading", { name: "prepare" })).closest("section")!
    await userEvent.click(within(stage).getByRole("button", { name: /job 1/i }))
    expect(await screen.findByRole("tab", { name: "Summary", selected: true })).toBeInTheDocument()
    expect(await screen.findByRole("dialog")).toHaveTextContent("#1")
  })

  it("shows an empty state for a run without jobs", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(await screen.findByText("No output files")).toBeInTheDocument()
    expect(screen.getByText("This run produced no output files.")).toBeInTheDocument()
    expect(screen.queryByText("Project files")).not.toBeInTheDocument()
  })

  it("tells a live run without jobs that files are on their way", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "RUNNING" } })
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(await screen.findByText("No output files yet")).toBeInTheDocument()
    expect(screen.getByText("Files appear here as jobs produce them.")).toBeInTheDocument()
  })

  it("shows a failed producer's file as not produced when its directory is absent", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "FAILED" } })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, () => ({
      jobs: [{ ...job(1, "prepare", [], [], ["results/prep.csv"]), status: "FAILED" }],
      rules: [],
      rulegraph: null,
    }))
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PROJECT_ID}/workdir`, { detail: "File not found: results" }, 404)
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(await screen.findByText("not produced")).toBeInTheDocument()
    expect(screen.queryByText(/page not found/i)).not.toBeInTheDocument()
  })
})
