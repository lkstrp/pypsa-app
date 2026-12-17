import { QueryClient } from "@tanstack/react-query"
import { describe, expect, it, vi } from "vitest"
import { NETWORK_ENTRY, RUN } from "@/test/query-harness"
import { buildLibrary, LIBRARY_KINDS, type LibraryInput } from "./model"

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
})
