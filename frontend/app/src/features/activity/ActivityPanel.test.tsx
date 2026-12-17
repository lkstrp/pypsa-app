import { act, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import { useLayoutStore, type TabDescriptor } from "@/workspace"
import {
  LIST_META,
  RUN,
  RUN_JOBS,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { runKeys } from "@/lib/api/queries"
import { ActivityPanel } from "./ActivityPanel"

const runRow = (id: string, status: (typeof RUN)["status"], finished = 1) => ({
  ...RUN,
  id,
  project_id: "A",
  configfile: `config/${id}.yaml`,
  status,
  jobs_finished: finished,
  total_job_count: 100,
})

// Only the scheduled jobs have rows, far fewer than the run's total.
const jobs = (running: string) => ({
  ...RUN_JOBS,
  jobs: [
    { ...RUN_JOBS.jobs[0], snakemake_job_id: 1, status: "COMPLETED" as const },
    { ...RUN_JOBS.jobs[0], snakemake_job_id: 90, rule: running, status: "RUNNING" as const },
    { ...RUN_JOBS.jobs[0], snakemake_job_id: 91, rule: "plot", status: "QUEUED" as const },
  ],
})

let stub: FetchStub

const routeRuns = (finished: number) =>
  stub.route("/api/v1/runs/", {
    data: [
      runRow("done1", "COMPLETED"),
      runRow("live1", "RUNNING", finished),
      runRow("wait1", "QUEUED"),
    ],
    meta: { ...LIST_META, total: 3, count: 3 },
  })

beforeEach(() => {
  stub = stubFetch()
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("A")
  routeRuns(1)
  stub.route("/api/v1/runs/live1/jobs", jobs("solve"))
})

const render = (onOpen: (d: TabDescriptor) => void = vi.fn()) =>
  renderApp(<ActivityPanel projectId="A" onOpen={onOpen} />, {
    route: "/projects/A",
    stub,
    auth: { version: { runs_enabled: true } },
  })

describe("ActivityPanel", () => {
  it("lists running and queued runs first", async () => {
    render()
    await screen.findByRole("button", { name: /done1/ })
    const names = screen.getAllByRole("button").map((b) => b.textContent ?? "")
    const at = (id: string) => names.findIndex((n) => n.includes(id))
    expect(at("live1")).toBeLessThan(at("done1"))
    expect(at("wait1")).toBeLessThan(at("done1"))
  })

  it("counts a running run's jobs against the run's total and names the running rules", async () => {
    render()
    expect(await screen.findByText(/1 of 100 jobs/)).toBeInTheDocument()
    expect(await screen.findByText(/solve/)).toBeInTheDocument()
  })

  it("refreshes the count and the running rules on a refetch", async () => {
    const { client } = render()
    expect(await screen.findByText(/solve/)).toBeInTheDocument()
    routeRuns(2)
    stub.route("/api/v1/runs/live1/jobs", jobs("plot_summary"))
    await act(async () => {
      await client.invalidateQueries({ queryKey: runKeys.lists() })
      await client.invalidateQueries({ queryKey: runKeys.jobs("live1") })
    })
    // Well under the 5 s poll, so only the invalidation can bring the new values in.
    expect(await screen.findByText(/2 of 100 jobs/, {}, { timeout: 1000 })).toBeInTheDocument()
    expect(await screen.findByText(/plot_summary/, {}, { timeout: 1000 })).toBeInTheDocument()
  })

  it("keeps a failed first load inside the panel", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    stub.route("/api/v1/runs/", { detail: "boom" }, 500)
    renderApp(
      <>
        <span>outside</span>
        <ActivityPanel projectId="A" onOpen={vi.fn()} />
      </>,
      { route: "/projects/A", stub, auth: { version: { runs_enabled: true } } },
    )
    expect(await screen.findByRole("alert")).toBeInTheDocument()
    expect(screen.getByText("outside")).toBeInTheDocument()
  })

  it("opens the run on a click", async () => {
    const onOpen = vi.fn()
    render(onOpen)
    await userEvent.click(await screen.findByRole("button", { name: /done1/ }))
    expect(onOpen).toHaveBeenCalledWith({ kind: "run", runId: "done1", projectId: "A" })
  })
})
