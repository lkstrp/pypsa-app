import { describe, expect, it } from "vitest"
import { act, waitFor } from "@testing-library/react"
import { useQueryClient } from "@tanstack/react-query"
import { renderAppHook, stubFetch } from "@/test/query-harness"
import type { RunJob } from "@/lib/api/types"
import { baseName, dirName, fileKind, useDataFiles } from "./data-card-model"

const NETWORKS = new Set(["results/networks/base.record"])

describe("fileKind", () => {
  it.each([
    ["results/networks/base.record", "network"],
    ["results/base.nc", "grid"],
    ["data/era5.zarr", "grid"],
    ["data/cutout.tif", "grid"],
    ["resources/shapes/regions.geojson", "geometry"],
    ["resources/geo/regions.gpkg", "geometry"],
    ["resources/shapes/regions.shp", "geometry"],
    ["resources/shapes/regions.parquet", "geometry"],
    ["resources/regions.geojson", "other"],
    ["results/costs.csv", "table"],
    ["results/costs.parquet", "table"],
    ["results/costs.xlsx", "table"],
    ["results/plot.png", "figure"],
    ["results/plot.svg", "figure"],
    ["results/plot.pdf", "figure"],
    ["results/plot.html", "figure"],
    ["logs/solve.log", "log"],
    ["config.yaml", "other"],
    ["RESULTS/PLOT.PNG", "figure"],
  ])("%s is %s", (path, kind) => {
    expect(fileKind(path, NETWORKS)).toBe(kind)
  })
})

describe("path parts", () => {
  it("splits directory and basename", () => {
    expect(dirName("a/b/c.nc")).toBe("a/b")
    expect(dirName("c.nc")).toBe("")
    expect(baseName("a/b/c.nc")).toBe("c.nc")
  })
})

const PID = "p1"
const dirListing = (path: string, entries: object[], source = "version") => ({
  path,
  at: "",
  entries,
  stale: false,
  source,
  run_id: null,
})
const entry = (path: string, over: object = {}) => ({
  name: baseName(path),
  path,
  kind: "file",
  size: 10,
  media_type: null,
  digest: null,
  ...over,
})
const job = (status: string, id: number, outputs: string[]) =>
  ({ snakemake_job_id: id, rule: "r", status, outputs }) as RunJob

describe("useDataFiles", () => {
  it("maps entry and producer to a state, one query per directory", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, (req) => {
      const dir = new URL(req.url, "http://x").searchParams.get("path")
      return dir === "a"
        ? dirListing("a", [entry("a/present.csv"), entry("a/lazy.csv", { size: 100 })])
        : dirListing("b", [])
    })
    const jobs = [
      job("FAILED", 2, ["b/failed.csv"]),
      job("QUEUED", 3, ["b/queued.csv"]),
      job("RUNNING", 4, ["b/running.csv"]),
      job("COMPLETED", 5, ["b/done.csv"]),
    ]
    const paths = [
      "a/present.csv",
      "a/lazy.csv",
      "a/other.csv",
      "b/failed.csv",
      "b/queued.csv",
      "b/running.csv",
      "b/done.csv",
    ]
    const { result } = renderAppHook(
      () => useDataFiles(PID, paths, { jobs, live: false, runId: "r1" }),
      {
        stub: http,
      },
    )
    await waitFor(() => expect(result.current[0].state).toBe("ready"))
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path.endsWith("/files"))).toHaveLength(2),
    )
    expect(result.current.map((f) => f.state)).toEqual([
      "ready",
      "ready",
      "missing",
      "not_produced",
      "not_produced",
      "not_produced",
      "missing",
    ])
    expect(result.current[3].producer).toBe(2)
    expect(result.current[0].gist).toBe("Table")
    const listed = http.requests.filter((r) => r.path.endsWith("/files"))
    expect(listed.map((r) => new URL(r.url, "http://x").searchParams.get("at"))).toEqual([
      "run:r1",
      "run:r1",
    ])
  })

  it("keeps a never-finished producer pending only while the run is live", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, () => dirListing("b", []))
    const jobs = [job("QUEUED", 3, ["b/queued.csv"]), job("RUNNING", 4, ["b/running.csv"])]
    const paths = ["b/queued.csv", "b/running.csv"]
    const { result } = renderAppHook(
      () => useDataFiles(PID, paths, { jobs, live: true, runId: "r1" }),
      {
        stub: http,
      },
    )
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path.endsWith("/files"))).toHaveLength(1),
    )
    await waitFor(() => expect(result.current.map((f) => f.state)).toEqual(["pending", "pending"]))
  })
})

describe("useDataFiles with no version of the run kept", () => {
  it("marks a settled run's files read from the current files, not while it is live", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, (req) => {
      const dir = new URL(req.url, "http://x").searchParams.get("path")
      return dir === "a"
        ? dirListing("a", [entry("a/x.csv")], "current")
        : dirListing("b", [entry("b/y.csv")], "version")
    })
    const paths = ["a/x.csv", "b/y.csv"]
    const settled = renderAppHook(
      () => useDataFiles(PID, paths, { jobs: [], live: false, runId: "r1" }),
      { stub: http },
    )
    await waitFor(() => expect(settled.result.current.map((f) => f.current)).toEqual([true, false]))
    const live = renderAppHook(
      () => useDataFiles(PID, paths, { jobs: [], live: true, runId: "r1" }),
      { stub: http },
    )
    await waitFor(() => expect(live.result.current[0].state).toBe("ready"))
    expect(live.result.current.map((f) => f.current)).toEqual([false, false])
  })
})

describe("useDataFiles with a dropped run version", () => {
  it("reports every output of a run whose snapshot is gone as gone, not missing", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/networks", { data: [] })
    http.route(
      "/api/v1/projects/p1/files",
      { detail: "The files of this run are no longer kept", code: "run_version_gone" },
      404,
    )
    const jobs = [
      { snakemake_job_id: 5, rule: "r", status: "COMPLETED", outputs: ["a/x.csv"] },
    ] as RunJob[]
    const { result } = renderAppHook(
      () => useDataFiles("p1", ["a/x.csv"], { jobs, live: false, runId: "r1" }),
      { stub: http },
    )
    await waitFor(() => expect(result.current[0].state).toBe("gone"))
  })
})

describe("useDataFiles across the live-to-terminal transition", () => {
  it("rereads the listing when a live run turns terminal", async () => {
    const http = stubFetch()
    let source = "current"
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, () => dirListing("a", [entry("a/x.csv")], source))
    const hook = renderAppHook(
      ({ live }: { live: boolean }) =>
        useDataFiles(PID, ["a/x.csv"], { jobs: [], live, runId: "r1" }),
      { stub: http, initialProps: { live: true } },
    )
    await waitFor(() => expect(hook.result.current[0].state).toBe("ready"))
    // The run settles and its snapshot is kept: the server now answers from the version.
    source = "version"
    const reads = () => http.requests.filter((r) => r.path.endsWith("/files")).length
    const before = reads()
    act(() => hook.rerender({ live: false }))
    await waitFor(() => expect(reads()).toBeGreaterThan(before))
    await waitFor(() => expect(hook.result.current[0].current).toBe(false))
  })
})

describe("useDataFiles when a terminal run's publication settles", () => {
  it("rereads the listing when the run's published flag turns true", async () => {
    const http = stubFetch()
    let source = "current"
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, () => dirListing("a", [entry("a/x.csv")], source))
    const hook = renderAppHook(
      ({ published }: { published: boolean }) =>
        useDataFiles(PID, ["a/x.csv"], { jobs: [], live: false, published, runId: "r1" }),
      { stub: http, initialProps: { published: false } },
    )
    await waitFor(() => expect(hook.result.current[0].current).toBe(true))
    // The run's snapshot is published: the server now answers from the version.
    source = "version"
    act(() => hook.rerender({ published: true }))
    await waitFor(() => expect(hook.result.current[0].current).toBe(false))
  })
})

describe("useDataFiles when a cached directory turns gone", () => {
  it("a gone refetch overrides cached entries of the run's directory", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/networks", { data: [] })
    http.route("/api/v1/projects/p1/files", () => dirListing("a", [entry("a/x.csv")]))
    const { result } = renderAppHook(
      () => ({
        files: useDataFiles("p1", ["a/x.csv"], {
          jobs: [job("COMPLETED", 5, ["a/x.csv"])],
          live: false,
          runId: "r1",
        }),
        qc: useQueryClient(),
      }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.files[0].state).toBe("ready"))
    http.route(
      "/api/v1/projects/p1/files",
      { detail: "The files of this run are no longer kept", code: "run_version_gone" },
      404,
    )
    await result.current.qc.refetchQueries()
    await waitFor(() => expect(result.current.files[0].state).toBe("gone"))
  })
})

describe("useDataFiles when a cached current directory turns gone", () => {
  it("a gone file is not marked as read from the current files", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/networks", { data: [] })
    http.route("/api/v1/projects/p1/files", () => dirListing("a", [entry("a/x.csv")], "current"))
    const { result } = renderAppHook(
      () => ({
        files: useDataFiles("p1", ["a/x.csv"], { jobs: [], live: false, runId: "r1" }),
        qc: useQueryClient(),
      }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.files[0].current).toBe(true))
    http.route(
      "/api/v1/projects/p1/files",
      { detail: "The files of this run are no longer kept", code: "run_version_gone" },
      404,
    )
    await result.current.qc.refetchQueries()
    await waitFor(() => expect(result.current.files[0].state).toBe("gone"))
    expect(result.current.files[0].current).toBe(false)
  })
})
