import type { SingleDescriptor } from "@/workspace"
import { act, cleanup, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import "@/workspace/kinds"
import { documentKeys } from "@/lib/api/queries"
import { queryClientOptions } from "@/lib/api/query-client"
import { compareCommands } from "@/shell/commands"
import { mapDoc } from "@/test/fixtures/documents"
import { ME, renderApp, RUN, stubFetch, type FetchStub } from "@/test/query-harness"
import { bindUser } from "@/lib/user-storage"
import {
  focusedGroup,
  focusedRef,
  refOf,
  TabProvider,
  useLayoutStore,
  useTabEntry,
} from "@/workspace"
import { fromWireSurface, toWireSurface } from "@/workspace/assistant-layout/wire"
import { decodeLayout, encodeLayout } from "@/workspace/layout/codec"
import { refKey } from "@/workspace/layout/model"
import { LAYOUT_STORAGE_KEY } from "@/workspace/layout/store"
import { itemDesc, resetLayoutStore, seedTabs } from "@/workspace/layout/test-support"
import { rendererOf } from "@/workspace/registry"
import { decodeCompareId, encodeCompareId } from "./compare-id"
import type { CompareDescriptor } from "./kind"
import CompareView from "./CompareView"

const report = (reportId: string): SingleDescriptor => ({
  kind: "report",
  reportId,
  projectId: "p1",
})
const network = (path: string): SingleDescriptor => ({
  kind: "network",
  path,
  projectId: "p1",
})
const run = (runId: string): SingleDescriptor => ({
  kind: "run",
  runId,
  projectId: "p1",
})
const compare = (a: SingleDescriptor, b: SingleDescriptor): CompareDescriptor => ({
  kind: "compare",
  projectId: "p1",
  a,
  b,
})

describe("compare id", () => {
  it("is the string the backend reads", () => {
    expect(encodeCompareId(report("a"), run("b"))).toBe("report:a|run:b")
  })

  it.each(["a|b", "a:b", "a/b", "a b%c", "it's (1)!*~"])("round-trips a path of %s", (path) => {
    const id = encodeCompareId(network(path), report("r"))
    expect(decodeCompareId(id, "p1")).toEqual({
      a: network(path),
      b: report("r"),
    })
  })

  it("escapes the separators so the halves stay apart", () => {
    expect(encodeCompareId(network("a|b:c/d"), run("b"))).toBe("network:a%7Cb%3Ac%2Fd|run:b")
  })

  it("leaves the characters Python quote is told to keep, as encodeURIComponent does", () => {
    expect(encodeCompareId(network("it's (1)!*~"), run("b"))).toBe("network:it's%20(1)!*~|run:b")
  })

  it("reads what the backend writes for a space and a slash", () => {
    expect(decodeCompareId("network:results/a%20b.nc|run:b", "p1")?.a).toEqual(
      network("results/a b.nc"),
    )
  })

  it("refuses a nested compare, a surface with itself and a malformed id", () => {
    expect(decodeCompareId("compare:report:a|run:b|run:c", "p1")).toBeNull()
    expect(decodeCompareId("compare:x|run:b", "p1")).toBeNull()
    expect(decodeCompareId("report:a|report:a", "p1")).toBeNull()
    expect(decodeCompareId("report:a", "p1")).toBeNull()
    expect(decodeCompareId("report:a|nope:b", "p1")).toBeNull()
    expect(decodeCompareId("report:%E0|run:b", "p1")).toBeNull()
  })
})

/** Stands in for the real network content. */
function Probe() {
  const { entry, setFields } = useTabEntry()
  return (
    <button onClick={() => setFields({ component: "picked" })}>
      {entry.desc.kind === "network" ? entry.desc.path : "?"}:
      {entry.state.fields.component ?? "none"}
    </button>
  )
}

const original = rendererOf("network")!
const realContent = original.content
const realUseName = original.useName
const realUseOwner = original.useOwner

describe("compare tab", () => {
  const desc = compare(network("n1.nc"), network("n2.nc"))

  beforeEach(() => {
    bindUser(ME.id)
    original.content = Probe
    original.useName = (d) => (d as unknown as { path: string }).path
    original.useOwner = (d) => ({ projectId: (d as unknown as SingleDescriptor).projectId })
    seedTabs([desc])
  })
  afterEach(() => {
    // Unmount first, the restored kind would run its real hooks in a mounted half.
    cleanup()
    original.content = realContent
    original.useName = realUseName
    original.useOwner = realUseOwner
    resetLayoutStore()
    localStorage.clear()
  })

  const view = () =>
    render(
      <TabProvider groupId="g1" desc={desc}>
        <CompareView />
      </TabProvider>,
    )

  /** The compare tab of a good network half beside `other`, under the app's providers. */
  const viewBeside = (other: SingleDescriptor, stub: FetchStub, client?: QueryClient) => {
    const pair = compare(network("n1.nc"), other)
    resetLayoutStore()
    seedTabs([pair])
    renderApp(
      <TabProvider groupId="g1" desc={pair}>
        <CompareView />
      </TabProvider>,
      { stub, client, auth: { version: { runs_enabled: true } } },
    )
  }
  const half = (kind: string) =>
    within(document.querySelector<HTMLElement>(`[data-compare-half="${kind}"]`)!)

  it("shows a run of another project as missing and closes the whole tab from it", async () => {
    const stub = stubFetch()
    stub.route("/api/v1/runs/j1", { ...RUN, project_id: "p2" })
    viewBeside(run("j1"), stub)
    expect(await screen.findByText("This run no longer exists")).toBeInTheDocument()
    expect(half("network").getByRole("button", { name: "n1.nc:none" })).toBeInTheDocument()

    await userEvent.click(half("run").getByRole("button", { name: "Close tab" }))
    expect(focusedRef(useLayoutStore.getState())).toBeFalsy()
  })

  it("never mounts a cached map of another project", async () => {
    const map = rendererOf("map")!
    const content = map.content
    const mounted = vi.fn()
    map.content = () => {
      mounted()
      return null
    }
    try {
      const client = new QueryClient({ defaultOptions: queryClientOptions.defaultOptions })
      client.setQueryData(documentKeys.detail("m1"), mapDoc({ project_id: "p2" }))
      viewBeside({ kind: "map", mapId: "m1", projectId: "p1" }, stubFetch(), client)
      expect(await screen.findByText("This map no longer exists")).toBeInTheDocument()
      expect(mounted).not.toHaveBeenCalled()
    } finally {
      map.content = content
    }
  })

  it("shows a failed half's own error beside a working one", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    const stub = stubFetch()
    stub.route("/api/v1/runs/j1", { detail: "boom" }, 500)
    viewBeside(run("j1"), stub)
    expect(await screen.findByText("Could not load this run")).toBeInTheDocument()
    expect(half("run").getByText("Run")).toBeInTheDocument()

    await userEvent.click(half("network").getByRole("button", { name: "n1.nc:none" }))
    expect(half("network").getByRole("button", { name: "n1.nc:picked" })).toBeInTheDocument()
  })

  it("renders both halves under a header naming each", async () => {
    view()
    const halves = document.querySelectorAll("[data-compare-half]")
    expect(halves).toHaveLength(2)
    expect(within(halves[0] as HTMLElement).getByText("n1.nc")).toBeTruthy()
    expect(await screen.findByRole("button", { name: "n2.nc:none" })).toBeTruthy()
  })

  it("keeps each half's view state apart, under the surface's own key", async () => {
    view()
    await act(async () => {
      await userEvent.click(await screen.findByRole("button", { name: "n1.nc:none" }))
    })
    expect(screen.getByRole("button", { name: "n1.nc:picked" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "n2.nc:none" })).toBeTruthy()
    const state = useLayoutStore.getState().projects.p1.viewState
    expect(state[refKey(refOf(network("n1.nc")))]?.fields.component).toBe("picked")
  })

  it("keeps the halves' view state when the browser stores the workspace", () => {
    useLayoutStore.getState().setFields(refOf(network("n1.nc")), { component: "picked" })
    const stored = JSON.parse(localStorage.getItem(`${LAYOUT_STORAGE_KEY}:${ME.id}`)!).state
    expect(Object.keys(stored.projects.p1.viewState)).toContain(refKey(refOf(network("n1.nc"))))
  })

  it("is named after both halves", () => {
    const name = rendererOf("compare")!.useName(desc as never)
    expect(name).toBe("Compare · n1.nc, n2.nc")
  })

  it("survives a layout link round trip", () => {
    const layout = useLayoutStore.getState().projects.p1.history.present
    const hash = encodeLayout(layout)!
    const back = decodeLayout(hash, "p1")
    expect(back).toMatchObject({ unresolved: [] })
    expect("layout" in back && back.layout.groups[0].tabs[0].ref).toEqual(refOf(desc))
  })

  it("maps a wire surface to the descriptor and back", () => {
    const wire = { kind: "compare", id: "report:a|network:results%2Fa%20b.nc" }
    const ref = fromWireSurface(wire, "p1")!
    expect(ref).toEqual({ kind: "compare", id: wire.id })
    expect(toWireSurface(ref, "p1")).toEqual(wire)
    expect(fromWireSurface({ kind: "compare", id: "compare:report:a|run:b" }, "p1")).toBeNull()
  })
})

describe("Compare with…", () => {
  beforeEach(() => seedTabs([report("r1"), run("u1"), network("n1.nc")]))
  afterEach(resetLayoutStore)

  it("offers the other open surfaces and opens one compare tab with the focused one", () => {
    const cmds = compareCommands()
    expect(cmds).toHaveLength(2)
    cmds[0].run({} as never)
    const s = useLayoutStore.getState()
    expect(focusedRef(s)).toEqual({
      kind: "compare",
      id: encodeCompareId(report("r1"), run("u1")),
    })
    expect(focusedGroup(s)?.tabs.filter((t) => t.ref.kind === "compare")).toHaveLength(1)
  })

  it("leaves out chart and table tabs, focused or not", () => {
    const chart = itemDesc("c1", "p1")
    seedTabs([report("r1"), chart, run("u1")])
    expect(compareCommands().map((c) => c.id)).toEqual(["compare.run.u1"])
    seedTabs([chart, report("r1")])
    expect(compareCommands()).toEqual([])
  })

  it("offers nothing when the focused tab is a compare", () => {
    seedTabs([compare(report("a"), report("b")), run("u1")])
    expect(compareCommands()).toEqual([])
  })
})
