/**
 * One board watcher per open tab feeds the attention store, and the board section's mount
 * registration counts as on screen.
 */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { fixture } from "@/test/fixtures/charts/test-fixtures"
import { boardKeys, networkKeys } from "@/lib/api/queries"
import { resetAttention, useAttention } from "@/workspace/attention"
import { resetLayoutStore, seedTabs } from "@/workspace/layout/test-support"
import type { Board } from "@/lib/api/types"
import { NETWORK_ENTRY, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import {
  TabPage,
  TabProvider,
  TabWatchers,
  refOf,
  tabKey,
  useLayoutStore,
  useUnseen,
  type TabDescriptor,
  type TabKind,
} from "@/workspace"

import { useBoardWatch, type SectionView } from "./watch"

const PATH = NETWORK_ENTRY.path
const DESC: TabDescriptor = { kind: "network", path: PATH, projectId: "p1" }
const KEY = tabKey(DESC)
const LIST = "/api/v1/projects/p1/networks"
const BOARD = "/api/v1/projects/p1/boards/results"

const board = (ids: string[], version = "v1"): Board => ({
  scope_kind: "results",
  scope_id: PATH,
  name: "base",
  version,
  figures: ids.map((id) => ({
    entry_id: id,
    slug: null,
    title: id,
    gist: "",
    origin: "catalogue",
    document: null,
    definition: fixture("statistics.bar").definition,
  })),
  hidden: [],
  skipped: [],
  missing: [],
})

const FAKE_KIND = {
  sections: [
    {
      id: "results",
      label: "Results",
      unseenLabel: "New results",
      fields: [],
      component: () => null,
    },
    { id: "map", label: "Map", fields: [], component: () => null },
  ],
  defaultSection: () => "results",
} as unknown as TabKind<TabDescriptor, string>

function Flags() {
  return <p data-testid="flags">{useUnseen(KEY).join(",")}</p>
}

const open = (...descs: TabDescriptor[]) => {
  seedTabs(descs)
  useLayoutStore.getState().setActiveProject("p1")
}

let http: FetchStub

/** The board requests the stub has seen. */
const boardPaths = () => http.requests.map((r) => r.path).filter((p) => p.includes("/boards/"))
let ids: string[]
let version: string

function setup(pane?: string) {
  if (pane) seedTabs([DESC], { fields: { section: pane } })
  const ui = (
    <>
      <TabWatchers />
      <Flags />
      {pane && (
        <TabProvider groupId="g1" desc={DESC}>
          <TabPage kind={FAKE_KIND} entity="x" />
        </TabProvider>
      )}
    </>
  )
  return renderApp(ui, { stub: http })
}

const flags = () => document.querySelector("[data-testid=flags]")!.textContent
const refetch = (client: { invalidateQueries: (o: { queryKey: unknown[] }) => Promise<void> }) =>
  act(() => client.invalidateQueries({ queryKey: boardKeys.all("p1") }))

beforeEach(() => {
  resetAttention()
  resetLayoutStore()
  ids = ["e1"]
  version = "v1"
  http = stubFetch()
  http.route(LIST, () => ({ data: [{ ...NETWORK_ENTRY, version }] }))
  http.route(BOARD, () => board(ids, version))
  http.route("/api/v1/projects/p1/boards/compare", () => ({
    ...board([]),
    scope_kind: "compare",
    scope_id: "r1",
  }))
  open(DESC)
})

describe("board watchers", () => {
  it("does not flag the first fetch, flags a new id while the tab is off screen", async () => {
    const { client } = setup("map")
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v1"))).toBeDefined(),
    )
    expect(flags()).toBe("")
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))
  })

  it("flags an inactive tab with no pane at all", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))
  })

  it("does not flag while the Results section is on screen", async () => {
    const { client } = setup("results")
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(flags()).toBe("")
  })

  it("does not re-run a watcher on a field write that leaves the open tabs alone", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v1"))).toBeDefined(),
    )
    await waitFor(() => expect(useAttention.getState().baselines[KEY]).toBeDefined())
    const before = useAttention.getState()
    act(() => useLayoutStore.getState().setFields(refOf(DESC), { carrier: "x" }))
    expect(useAttention.getState()).toBe(before)
  })

  it("does not flag a re-convert under a new version with the same ids", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v1"))).toBeDefined(),
    )
    version = "v2"
    await act(() => client.invalidateQueries({ queryKey: networkKeys.list("p1") }))
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v2"))).toBeDefined(),
    )
    expect(flags()).toBe("")
  })

  it("drops the flag of a closed tab and starts a fresh baseline on reopen", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))

    act(() => useLayoutStore.getState().close(refOf(DESC)))
    await waitFor(() => expect(flags()).toBe(""))

    ids = ["e1", "e2", "e3"]
    act(() => open(DESC))
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(flags()).toBe("")
  })

  it("keeps the flag of a tab in project A across a switch to project B and back", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "results", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))

    act(() => useLayoutStore.getState().setActiveProject("p2"))
    act(() => useLayoutStore.getState().setActiveProject("p1"))
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(flags()).toBe("results")
  })
})

describe("file board watcher", () => {
  it("flags Figure on a new entry id of an open file tab", async () => {
    const file: TabDescriptor = { kind: "file", path: "data/costs.csv", projectId: "p1" }
    http.route("/api/v1/projects/p1/boards/figure", () => ({
      ...board(ids),
      scope_kind: "figure",
      scope_id: "data/costs.csv",
    }))
    open(file)
    const { client } = renderApp(<TabWatchers />, { stub: http })
    await waitFor(() =>
      expect(
        client.getQueryData(boardKeys.board("p1", "figure", "data/costs.csv", null)),
      ).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(useAttention.getState().unseen[tabKey(file)]).toEqual(["figure"]))
  })
})

describe("run board watcher", () => {
  it("flags Compare on a new compare entry while the section is off screen", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    const runKey = tabKey(run)
    http.route("/api/v1/projects/p1/boards/inputs", () => ({
      ...board([]),
      scope_kind: "inputs",
      scope_id: "test",
    }))
    http.route("/api/v1/projects/p1/boards/compare", () => ({
      ...board(ids),
      scope_kind: "compare",
      scope_id: "r1",
    }))
    http.route("/api/v1/runs/r1", () => ({
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      run_folder: "test",
    }))
    open(run)
    const { client } = renderApp(<TabWatchers />, { stub: http })
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "compare", "r1", null))).toBeDefined(),
    )
    expect(useAttention.getState().unseen[runKey] ?? []).toEqual([])
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(useAttention.getState().unseen[runKey]).toEqual(["compare"]))
  })

  it("flags Inputs on a new entry id while the section is off screen", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    const runKey = tabKey(run)
    http.route("/api/v1/projects/p1/boards/inputs", () => ({
      ...board(ids),
      scope_kind: "inputs",
      scope_id: "test",
    }))
    http.route("/api/v1/runs/r1", () => ({
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      run_folder: "test",
    }))
    open(run)
    const { client } = renderApp(<TabWatchers />, { stub: http })
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "inputs", "test", null))).toBeDefined(),
    )
    expect(useAttention.getState().unseen[runKey] ?? []).toEqual([])
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(useAttention.getState().unseen[runKey]).toEqual(["inputs"]))
  })

  it("does not flag Inputs while the section is on screen", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    const runKey = tabKey(run)
    http.route("/api/v1/projects/p1/boards/inputs", () => ({
      ...board(ids),
      scope_kind: "inputs",
      scope_id: "test",
    }))
    http.route("/api/v1/runs/r1", () => ({
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      run_folder: "test",
    }))
    open(run)
    const inputsKind = {
      sections: [
        {
          id: "inputs",
          label: "Inputs",
          unseenLabel: "New inputs",
          fields: [],
          component: () => null,
        },
      ],
      defaultSection: () => "inputs",
    } as unknown as TabKind<TabDescriptor, string>
    seedTabs([run], { fields: { section: "inputs" } })
    const { client } = renderApp(
      <>
        <TabWatchers />
        <TabProvider groupId="g1" desc={run}>
          <TabPage kind={inputsKind} entity="x" />
        </TabProvider>
      </>,
      { stub: http },
    )
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "inputs", "test", null))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(useAttention.getState().unseen[runKey] ?? []).toEqual([])
  })

  it("requests no inputs board for a run without a folder", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    http.route("/api/v1/runs/r1", () => ({
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      run_folder: null,
    }))
    open(run)
    const { client } = renderApp(<TabWatchers />, { stub: http })
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "compare", "r1", null))).toBeDefined(),
    )
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(client.getQueriesData({ queryKey: [...boardKeys.all("p1"), "inputs"] })).toEqual([])
    expect(boardPaths()).toEqual(["/api/v1/projects/p1/boards/compare"])
  })

  it("flags Inputs and Compare independently", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    let inputs = ["i1"]
    let compare = ["c1"]
    http.route("/api/v1/projects/p1/boards/inputs", () => ({
      ...board(inputs),
      scope_kind: "inputs",
      scope_id: "test",
    }))
    http.route("/api/v1/projects/p1/boards/compare", () => ({
      ...board(compare),
      scope_kind: "compare",
      scope_id: "r1",
    }))
    http.route("/api/v1/runs/r1", () => ({
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      run_folder: "test",
    }))
    open(run)
    const { client } = renderApp(<TabWatchers />, { stub: http })
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "inputs", "test", null))).toBeDefined(),
    )
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "compare", "r1", null))).toBeDefined(),
    )
    compare = ["c1", "c2"]
    await refetch(client)
    await waitFor(() => expect(useAttention.getState().unseen[tabKey(run)]).toEqual(["compare"]))
    inputs = ["i1", "i2"]
    await refetch(client)
    await waitFor(() =>
      expect([...useAttention.getState().unseen[tabKey(run)]].sort()).toEqual([
        "compare",
        "inputs",
      ]),
    )
  })

  it("reads nothing for a null view and a board for a view given directly", async () => {
    const views: SectionView[] = [
      ["inputs", null],
      ["compare", { kind: "compare", id: "r1" }],
    ]
    function Direct() {
      useBoardWatch({ kind: "run", runId: "r1", projectId: "p1" }, views)
      return null
    }
    const { client } = renderApp(<Direct />, { stub: http })
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "compare", "r1", null))).toBeDefined(),
    )
    expect(client.getQueriesData({ queryKey: [...boardKeys.all("p1"), "inputs"] })).toEqual([])
    expect(boardPaths()).toEqual(["/api/v1/projects/p1/boards/compare"])
  })
})
