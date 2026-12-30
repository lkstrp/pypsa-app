/** The outputs tab: the files a run produced, by stage. */
import { screen, waitFor, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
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
  http.route(`/api/v1/projects/${PROJECT_ID}/files`, {
    path: "",
    at: "",
    entries: [],
    stale: false,
    source: "current",
    run_id: null,
  })
}

async function openOutputs(override = () => {}) {
  const { default: userEvent } = await import("@testing-library/user-event")
  setup({ runOverrides: { status: "COMPLETED" } })
  routeAll()
  override()
  await loaded()
  await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
  return userEvent
}

describe("RunPage outputs tab", () => {
  it("omits files a later job consumed, shows the last stage first and leads it with its networks", async () => {
    await openOutputs()
    const headings = await screen.findAllByRole("heading", { level: 3 })
    expect(headings.map((h) => h.textContent)).toEqual(["solve", "prepare"])
    expect(screen.queryByText("mid.nc")).not.toBeInTheDocument()
    expect(screen.getByText("prep.csv")).toBeInTheDocument()
    const names = within(headings[0].closest("section")!)
      .getAllByText(/^(base\.record|solved\.csv)$/)
      .map((n) => n.textContent)
    expect(names).toEqual(["base.record", "solved.csv"])
  })

  it("lists results that a final rule all collects", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { status: "COMPLETED" } })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, () => ({
      jobs: [
        job(0, "all", [1], ["results/output.txt"], []),
        job(1, "write_output", [], [], ["results/output.txt"]),
      ],
      rules: [],
      rulegraph: null,
    }))
    http.route(`/api/v1/projects/${PROJECT_ID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PROJECT_ID}/files`, {
      path: "",
      at: "",
      entries: [],
      stale: false,
      source: "current",
      run_id: null,
    })
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(await screen.findByText("output.txt")).toBeInTheDocument()
    expect(screen.queryByText("No output files")).not.toBeInTheDocument()
  })

  it("links a ready card to its file tab with this run", async () => {
    await openOutputs(() =>
      http.route(`/api/v1/projects/${PROJECT_ID}/files`, () => ({
        path: "results",
        at: `run:${RUN_ID}`,
        entries: [{ name: "prep.csv", path: "results/prep.csv", kind: "file", size: 1 }],
        stale: false,
        source: "snapshot",
        run_id: RUN_ID,
      })),
    )
    expect(await screen.findByRole("link", { name: "prep.csv" })).toHaveAttribute(
      "href",
      `/projects/${PROJECT_ID}/files/results/prep.csv?run=${RUN_ID}`,
    )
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
    http.route(`/api/v1/projects/${PROJECT_ID}/files`, { detail: "File not found: results" }, 404)
    await loaded()
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    expect(await screen.findByText("not produced")).toBeInTheDocument()
    expect(screen.queryByText(/page not found/i)).not.toBeInTheDocument()
  })

  it.each([
    { known: "by its directory", path: "zz/networks/base.nc", listed: [] },
    { known: "only from the listing", path: "zz/solved.nc", listed: ["zz/solved.nc"] },
  ])("reads the directory of a network known $known when it sorts last", async (row) => {
    const outputs = [...Array.from({ length: 40 }, (_, i) => `results/d${i}/x.csv`), row.path]
    await openOutputs(() => {
      http.route(`/api/v1/runs/${RUN_ID}/jobs`, () => ({
        jobs: [job(1, "solve", [], [], outputs)],
        rules: [],
        rulegraph: null,
      }))
      http.route(`/api/v1/projects/${PROJECT_ID}/networks`, {
        data: row.listed.map((path) => ({
          path,
          name: "Solved",
          state: "ready" as const,
          origin: "workflow" as const,
          run_id: RUN_ID,
          version: "v1",
        })),
      })
    })
    const asked = () =>
      http.requests
        .filter((r) => r.path.endsWith("/files"))
        .map((r) => new URL(r.url, "http://x").searchParams.get("path"))
    await waitFor(() => expect(asked()).toContain(row.path.split("/").slice(0, -1).join("/")))
  })
})
