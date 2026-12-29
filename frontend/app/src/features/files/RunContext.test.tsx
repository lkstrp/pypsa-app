/** The jobs around a file opened from a run, and the run's kept version of it. */
import { act, screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { boardKeys, projectKeys, runKeys } from "@/lib/api/queries"
import { recordInvalidations, renderApp, RUN, stubFetch } from "@/test/query-harness"
import { RunContext } from "./RunContext"

const PATH = "results/costs.csv"
const NOTICE = "The run kept a version of this file that is not the project's current one."

const job = (id: number, rule: string, inputs: string[], outputs: string[]) => ({
  snakemake_job_id: id,
  rule,
  status: "COMPLETED",
  inputs,
  outputs,
})

function setup({
  jobs = [job(3, "solve", [], [PATH]), job(4, "plot", [PATH], [])],
  comparison = { kept: true, differs: false },
  run = {} as object,
  runStatus = 200,
  jobsStatus = 200,
  comparisonStatus = 200,
  runId = "r1",
} = {}) {
  const http = stubFetch()
  http.route(
    "/api/v1/runs/r1",
    { id: "r1", project_id: "p1", status: "COMPLETED", ...run },
    runStatus,
  )
  http.route("/api/v1/runs/r1/jobs", { jobs, rules: [], rulegraph: null }, jobsStatus)
  http.route("/api/v1/projects/p1/run-file", comparison, comparisonStatus)
  const view = renderApp(<RunContext projectId="p1" path={PATH} runId={runId} />, { stub: http })
  return { http, ...view }
}

const settled = (client: ReturnType<typeof setup>["client"]) =>
  waitFor(() => expect(client.isFetching()).toBe(0))

describe("run context jobs", () => {
  it("names the producer and the readers, each linked to its job", async () => {
    setup()

    expect(await screen.findByRole("link", { name: "solve (job 3)" })).toHaveAttribute(
      "href",
      "/projects/p1/runs/r1?section=execution&job=3",
    )
    expect(screen.getByRole("link", { name: "plot (job 4)" })).toHaveAttribute(
      "href",
      "/projects/p1/runs/r1?section=execution&job=4",
    )
    expect(screen.getByText("Produced by")).toBeInTheDocument()
    expect(screen.getByText("Read by")).toBeInTheDocument()
  })

  it("shows five readers and counts the rest", async () => {
    setup({ jobs: [1, 2, 3, 4, 5, 6, 7].map((i) => job(i, `read${i}`, [PATH], [])) })

    expect(await screen.findByText("and 2 more")).toBeInTheDocument()
    expect(screen.getAllByRole("link")).toHaveLength(5)
    expect(screen.queryByText("Produced by")).not.toBeInTheDocument()
  })
})

describe("run context notice", () => {
  it("offers the run's version when it differs from the current file", async () => {
    setup({ comparison: { kept: true, differs: true } })

    expect(await screen.findByText(NOTICE)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Download the run's version" })).toHaveAttribute(
      "href",
      "/api/v1/projects/p1/files/results/costs.csv?at=run%3Ar1&as=download",
    )
  })

  it("offers the run's version when the jobs cannot be read", async () => {
    setup({ comparison: { kept: true, differs: true }, jobsStatus: 500 })

    expect(await screen.findByText(NOTICE)).toBeInTheDocument()
    expect(screen.queryByText("Produced by")).not.toBeInTheDocument()
  })

  it.each([
    { kept: true, differs: false },
    { kept: false, differs: false },
    { kept: false, differs: true },
  ])("says nothing for kept=$kept differs=$differs", async (comparison) => {
    const { client } = setup({ comparison })
    await screen.findByText("Produced by")
    await settled(client)

    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument()
  })
})

describe("run context after a refetch", () => {
  const RUN = "/api/v1/runs/r1"

  it("keeps the notice when the run cannot be reread", async () => {
    const { http, client } = setup({ comparison: { kept: true, differs: true } })
    await screen.findByText(NOTICE)

    http.route(RUN, {}, 500)
    await act(async () => {
      await client.invalidateQueries({ queryKey: runKeys.detail("r1") })
      // The query tells its readers a task later.
      await new Promise((resolve) => setTimeout(resolve))
    })

    expect(client.getQueryState(runKeys.detail("r1"))?.status).toBe("error")
    expect(screen.getByText(NOTICE)).toBeInTheDocument()
  })

  it("drops the notice when the run is gone", async () => {
    const { http, client } = setup({ comparison: { kept: true, differs: true } })
    await screen.findByText(NOTICE)

    http.route(RUN, {}, 404)
    await act(() => client.invalidateQueries({ queryKey: runKeys.detail("r1") }))

    await waitFor(() => expect(screen.queryByText(NOTICE)).not.toBeInTheDocument())
  })
})

describe("run context when the run settles", () => {
  it.each([
    ["ends", { status: "RUNNING" }, { status: "COMPLETED" as const }],
    ["is delivered", { delivery: "pending" }, { delivery: "done" as const }],
  ])("rereads the file once the run %s", async (_, before, after) => {
    const { http, client } = setup({ run: before })
    await screen.findByText("Produced by")
    const seen = recordInvalidations(client)

    http.route("/api/v1/runs/r1", { ...RUN, id: "r1", project_id: "p1", ...after })
    await act(() => client.refetchQueries({ queryKey: runKeys.detail("r1"), exact: true }))

    await waitFor(() => expect(seen).toEqual([projectKeys.workdirRoot("p1"), boardKeys.all("p1")]))
  })
})

describe("run context without a comparison", () => {
  const FAILED = "The run's version of this file could not be compared."

  it("says so when the comparison failed", async () => {
    setup({ jobs: [], comparisonStatus: 503 })

    expect(await screen.findByText(FAILED)).toBeInTheDocument()
  })

  it("says nothing when there is nothing to compare", async () => {
    const { client } = setup({ comparisonStatus: 404 })
    await screen.findByText("Produced by")
    await settled(client)

    expect(screen.queryByText(FAILED)).not.toBeInTheDocument()
  })
})

describe("run context after a failed read", () => {
  it("says the run could not be read and keeps the version notice", async () => {
    setup({ comparison: { kept: true, differs: true }, runStatus: 500 })

    expect(await screen.findByText("The run could not be read.")).toBeInTheDocument()
    expect(await screen.findByText(NOTICE)).toBeInTheDocument()
    expect(screen.queryByText("Produced by")).not.toBeInTheDocument()
  })

  it("says the run's jobs could not be read", async () => {
    setup({ jobsStatus: 500 })

    expect(await screen.findByText("The run's jobs could not be read.")).toBeInTheDocument()
  })
})

describe("run context without a usable run", () => {
  it.each([
    ["no run", { runId: "" }],
    ["an unreadable run", { runStatus: 404 }],
    ["another project's run", { run: { project_id: "p2" } }],
  ])("shows nothing for %s", async (_, over) => {
    const { client, container } = setup({ comparison: { kept: true, differs: true }, ...over })
    await settled(client)

    expect(container.textContent).toBe("")
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })
})
