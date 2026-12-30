import { describe, expect, it } from "vitest"
import { act, waitFor } from "@testing-library/react"
import { useQueryClient } from "@tanstack/react-query"
import { renderAppHook, stubFetch } from "@/test/query-harness"
import type { RunDelivery, RunJob } from "@/lib/api/types"
import { baseName } from "@/lib/file-kind"
import { workdirPollInterval } from "@/lib/api/queries"
import { useDataFiles } from "./data-card-model"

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

  it("tells a directory entry from a file", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, () =>
      dirListing("a", [entry("a/plots", { kind: "dir" }), entry("a/x.csv")]),
    )
    const { result } = renderAppHook(
      () => useDataFiles(PID, ["a/plots", "a/x.csv"], { jobs: [], live: false, runId: "r1" }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.map((f) => f.state)).toEqual(["ready", "ready"]))
    expect(result.current.map((f) => f.directory)).toEqual([true, false])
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
  it("rereads the listing when the run's delivery is done", async () => {
    const http = stubFetch()
    let source = "current"
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, () => dirListing("a", [entry("a/x.csv")], source))
    const hook = renderAppHook(
      ({ delivery }: { delivery: RunDelivery }) =>
        useDataFiles(PID, ["a/x.csv"], { jobs: [], live: false, delivery, runId: "r1" }),
      { stub: http, initialProps: { delivery: "pending" as RunDelivery } },
    )
    await waitFor(() => expect(hook.result.current[0].current).toBe(true))
    // The run's snapshot landed, so the server now answers from the version.
    source = "version"
    act(() => hook.rerender({ delivery: "done" }))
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

describe("useDataFiles with more directories than it reads", () => {
  const paths = Array.from({ length: 100 }, (_, i) => `d${i}/x.csv`)
  const filesRequests = (http: ReturnType<typeof stubFetch>) =>
    http.requests.filter((r) => r.path.endsWith("/files"))

  it("reads the first 30 directories in path order and leaves the rest unread", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/files`, () => dirListing("d", []))
    const jobs = [job("FAILED", 7, ["d30/x.csv"])]
    const { result } = renderAppHook(
      () => ({
        files: useDataFiles(PID, paths, { jobs, live: true, runId: "r1" }),
        qc: useQueryClient(),
      }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.files[29].state).toBe("missing"))
    const asked = filesRequests(http).map((r) =>
      new URL(r.url, "http://x").searchParams.get("path"),
    )
    expect(new Set(asked)).toEqual(new Set(paths.slice(0, 30).map((p) => p.split("/")[0])))
    expect(result.current.files[30]).toEqual({
      path: "d30/x.csv",
      kind: "table",
      state: null,
      size: null,
      producer: 7,
      gist: "Table",
      current: false,
      directory: false,
    })
    const intervals = result.current.qc
      .getQueryCache()
      .getAll()
      .flatMap((q) => q.observers.map((o) => o.options.refetchInterval))
    expect(intervals.filter((i) => typeof i === "number")).toEqual(Array(30).fill(60_000))
  })

  it("polls a live run less often the more directories it reads", () => {
    expect(workdirPollInterval(true, 1)).toBe(5000)
    expect(workdirPollInterval(true, 10)).toBe(20_000)
    expect(workdirPollInterval(true, 30)).toBe(60_000)
    expect(workdirPollInterval(false, 30)).toBe(false)
  })
})
