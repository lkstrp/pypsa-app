import { QueryClient } from "@tanstack/react-query"
import { waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import {
  EMPTY_CONTENTS,
  LIST_META,
  NETWORK_ENTRY,
  renderAppHook,
  RUN,
  stubFetch,
} from "@/test/query-harness"
import { buildLibrary, LIBRARY_KINDS, type LibraryInput } from "./model"
import { useProjectListing } from "./use-project-listing"

const net = (path: string, name: string) => ({ ...NETWORK_ENTRY, path, name })

const input = (over: Partial<LibraryInput> = {}): LibraryInput => ({
  projectId: "p",
  lists: [
    { kind: "network", items: [net("results/networks/a.nc", "Alpha"), net("x/b.nc", "Beta")] },
    { kind: "report", items: [] },
  ],
  query: "",
  kinds: [],
  canEdit: true,
  open: vi.fn(),
  startRename: vi.fn(),
  queryClient: new QueryClient(),
  unseen: {},
  ...over,
})

describe("buildLibrary", () => {
  it("says an empty section in at most 40 characters", () => {
    for (const kind of LIBRARY_KINDS) {
      const { empty } = kind.explorer! as { empty?: string }
      expect(empty?.length ?? 0, kind.id).toBeLessThanOrEqual(40)
    }
  })

  it("lists the explorer kinds in order", () => {
    expect(LIBRARY_KINDS.map((k) => k.id)).toEqual(["report", "network", "inputs", "run", "map"])
  })

  it("keeps only the selected kinds", () => {
    expect(buildLibrary(input({ kinds: ["network"] })).map((s) => s.kind)).toEqual(["network"])
  })

  it("matches labels case-insensitively and drops sections without a match", () => {
    const sections = buildLibrary(input({ query: "ALP" }))
    expect(sections.map((s) => s.kind)).toEqual(["network"])
    expect(sections[0].count).toBe(1)
  })

  it("carries each row's descriptor", () => {
    const [section] = buildLibrary(input({ kinds: ["network"], query: "beta" }))
    const rows = section.body.state === "rows" ? section.body.groups.flatMap((g) => g.rows) : []
    expect(rows[0].desc).toMatchObject({ kind: "network", path: "x/b.nc" })
  })

  describe("run groups", () => {
    const runNets = [
      { ...net("r/a.nc", "Newer"), run_id: "r1" },
      { ...net("r/b.nc", "Older"), run_id: "r2" },
    ]
    const source = {
      enabled: true,
      pending: false,
      runs: [
        { ...RUN, id: "r1", status: "RUNNING" as const },
        { ...RUN, id: "r2", status: "COMPLETED" as const },
      ],
    }
    const groups = (query = "") => {
      const [section] = buildLibrary(
        input({
          kinds: ["network"],
          query,
          lists: [{ kind: "network", items: runNets, groupSource: source }],
        }),
      )
      return section.body.state === "rows" ? section.body.groups : []
    }

    it("carries the run's status icon, its menu and the fold of older runs", () => {
      const [newer, older] = groups()
      expect([newer.id, older.id]).toEqual(["run:r1", "run:r2"])
      expect(newer.foldable).toBe(true)
      expect(newer.icon).toBeTruthy()
      expect(newer.menu.map((m) => m.label)).toEqual(["Open run"])
      expect([newer.defaultFolded, older.defaultFolded]).toEqual([false, true])
    })

    it("unfolds every group while searching", () => {
      expect(groups("older").map((g) => g.defaultFolded)).toEqual([false])
    })
  })

  it("counts the total beyond the fetched page, and the shown rows while searching", () => {
    const lists = [{ kind: "network" as const, items: [net("x/b.nc", "Beta")], total: 900 }]
    const count = (query: string) =>
      buildLibrary(input({ lists, query, kinds: ["network"] }))[0].count
    expect(count("")).toBe(900)
    expect(count("beta")).toBe(1)
  })

  it("groups 10,000 networks in as many folders within budget", () => {
    const items = Array.from({ length: 10_000 }, (_, i) => net(`f${i}/n.nc`, `N${i}`))
    const many = input({ lists: [{ kind: "network", items }], kinds: ["network"] })
    const start = performance.now()
    const [section] = buildLibrary(many)
    expect(performance.now() - start).toBeLessThan(1500)
    const groups = section.body.state === "rows" ? section.body.groups : []
    expect(groups).toHaveLength(10_000)
    expect(groups.every((g) => g.rows.length === 1)).toBe(true)
  })

  it("gives a running run its jobs line and a finished one none", () => {
    const jobs = { total_job_count: 12, jobs_finished: 3 }
    const [section] = buildLibrary(
      input({
        kinds: ["run"],
        lists: [
          {
            kind: "run",
            items: [
              { ...RUN, ...jobs, id: "live", status: "RUNNING" as const },
              { ...RUN, ...jobs, id: "done", status: "COMPLETED" as const },
            ],
          },
        ],
      }),
    )
    const rows = section.body.state === "rows" ? section.body.loose : []
    expect(rows.map((r) => !!r.detail)).toEqual([true, false])
  })
})

describe("useProjectListing", () => {
  const listing = (runsEnabled: boolean) => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/p/contents", EMPTY_CONTENTS)
    stub.route("/api/v1/projects/p/documents", [])
    stub.route("/api/v1/projects/p/networks", { data: [] })
    // Newest first, as the server sorts them.
    stub.route("/api/v1/runs/", {
      data: (["COMPLETED", "QUEUED", "FAILED", "RUNNING"] as const).map((status) => ({
        ...RUN,
        id: status,
        status,
      })),
      meta: { ...LIST_META, total: 700, count: 4 },
    })
    return renderAppHook(() => useProjectListing("p"), {
      stub,
      auth: { version: { runs_enabled: runsEnabled } },
    })
  }

  it("lists every kind in order, live runs first and newest first within each part", async () => {
    const { result } = listing(true)
    const runs = () => result.current.find((l) => l.kind === "run")!
    await waitFor(() => expect(runs().items).toHaveLength(4))
    expect(result.current.map((l) => l.kind)).toEqual(LIBRARY_KINDS.map((k) => k.id))
    expect(runs().items!.map((r) => (r as { id: string }).id)).toEqual([
      "QUEUED",
      "RUNNING",
      "COMPLETED",
      "FAILED",
    ])
    expect(runs().total).toBe(700)
    const items = runs().items
    await waitFor(() => expect(result.current.every((l) => l.items)).toBe(true))
    expect(runs().items).toBe(items)
  })

  it("has no run section with runs off", async () => {
    const { result } = listing(false)
    const sections = () => buildLibrary(input({ projectId: "p", lists: result.current }))
    await waitFor(() =>
      expect(result.current.find((l) => l.kind === "run")!.unavailable).toBe(true),
    )
    await waitFor(() =>
      expect(result.current.filter((l) => !l.unavailable).every((l) => l.items)).toBe(true),
    )
    expect(sections().map((s) => s.kind)).not.toContain("run")
  })
})
