/**
 * URL <-> layout store routing through the real UrlSync bridge: entry links
 * open a surface and normalise to the layout hash, layout links are applied,
 * the write policy (replace only, settle first, unchanged skipped) and the undo
 * keys.
 */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { useLayoutEffect } from "react"
import {
  Route,
  Routes,
  useLocation,
  useNavigate,
  useNavigationType,
  type NavigateFunction,
  type Location,
} from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { toast } from "sonner"
import { Stage } from "@/workspace/stage"
import { encodeLayout } from "@/workspace/layout/codec"
import { activeSlice, refOf, useLayoutStore } from "@/workspace/layout/store"
import { stageKeys } from "@/workspace/layout/test-support"
import type { RunSummary } from "@/lib/api/types"
import {
  editorTabStrip,
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  NETWORK_ENTRY,
  LIST_META,
  RUN as RUN_DETAIL,
  PROJECT,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { AppShell } from "@/shell/AppShell"
import { isMac } from "@/lib/keys"
import { ShortcutHost } from "@/lib/shortcuts/dispatch"
import { useDialogStore } from "@/lib/stores/dialogs"
import { useShellStore } from "@/shell/store"
import { markDirty } from "@/workspace/close"
import { UrlSync } from "@/workspace/UrlSync"
import { networkDefinition } from "@/test/fixtures/charts/test-fixtures"
import WorkspaceShell from "@/workspace/WorkspaceShell"
// Capture the splitter's callbacks so a drag can be simulated; jsdom has no layout to drag.
const groups = vi.hoisted(() => ({
  props: [] as {
    onLayoutChange?: (l: Record<string, number>) => void
    onLayoutChanged?: (l: Record<string, number>, m?: unknown) => void
  }[],
}))
vi.mock("@/components/ui/resizable", async (original) => {
  const actual = await original<typeof import("@/components/ui/resizable")>()
  return {
    ...actual,
    ResizablePanelGroup: (props: Parameters<typeof actual.ResizablePanelGroup>[0]) => {
      groups.props.push(props as never)
      return <actual.ResizablePanelGroup {...props} />
    },
  }
})
// Warm the run tab's lazy chunk, whose on-demand transform would blow the findBy budget.
import "@/features/runs/RunPage"

const RUN: RunSummary = {
  id: "r1",
  status: "RUNNING",
  study_id: null,
  workflow: "https://github.com/PyPSA/pypsa-eur",
  configfile: "config/a.yaml",
  backend: { id: "b1", name: "local", is_active: true },
  created_at: "2026-01-01T00:00:00Z",
  project_id: "A",
  effective_role: "owner",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  cancelled_for_budget: false,
}

let fetchStub: FetchStub
let runsEnabled = true

beforeEach(() => {
  runsEnabled = true
  fetchStub = stubFetch()
  routeProject(
    fetchStub,
    {
      ...PROJECT,
      id: "A",
      name: "Alpha",
      effective_role: "owner",
      workflow_url: "https://github.com/PyPSA/pypsa-eur",
    },
    { contents: { ...EMPTY_CONTENTS, runs: [RUN] } },
  )
  fetchStub.route("/api/v1/projects/A/workflow", {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: null,
    branch: null,
  })
  fetchStub.route("/api/v1/projects/A/networks/detail", {
    ...NETWORK_ENTRY,
    effective_role: "owner",
  })
  // The network tab opens on Results: an empty board for it to read.
  fetchStub.route("/api/v1/projects/A/boards/results", {
    scope_kind: "results",
    scope_id: "results/networks/base.record",
    name: "base",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
    missing: [],
  })
  fetchStub.route("/api/v1/projects/A/files", {
    path: "data",
    at: "",
    entries: [
      {
        name: "costs.csv",
        path: "data/costs.csv",
        kind: "file",
        size: 10,
        media_type: null,
        digest: null,
      },
    ],
    stale: false,
    source: "current",
    run_id: null,
  })
  fetchStub.route("/api/v1/projects/A/boards/figure", {
    scope_kind: "figure",
    scope_id: "data/costs.csv",
    name: "costs.csv",
    version: "v1",
    figures: [
      {
        entry_id: "file-bars",
        slug: "file-bars",
        title: "Bars",
        gist: "",
        origin: "catalogue",
        document: null,
        definition: networkDefinition("statistics.bar", ["data/costs.csv"]),
      },
    ],
    hidden: [],
    skipped: [],
    missing: [],
  })
  fetchStub.route("/api/v1/charts/render", { detail: "no render in this test" }, 422)
  fetchStub.route("/api/v1/projects/A/networks/map", EMPTY_MAP_GEO)
  fetchStub.route("/api/v1/projects/A/networks/map/sources", EMPTY_MAP_SOURCES)
  fetchStub.route("/api/v1/projects/A/networks/components/Carrier", {
    columns: [],
    attributes: {},
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  fetchStub.route("/api/v1/projects/", { data: [], meta: LIST_META })
  // Project Z does not exist: everything under it answers the way the server does.
  for (const sub of ["", "/networks", "/contents", "/boards/results"]) {
    fetchStub.route(`/api/v1/projects/Z${sub}`, { detail: "Project not found" }, 404)
  }
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  useShellStore.setState(useShellStore.getInitialState())
  vi.spyOn(toast, "error").mockImplementation(() => "")
})

/** What the tests drive and read of the router: navigate, and where it currently is. */
interface RouterProbe {
  navigate: NavigateFunction
  state: { location: Location; type: string }
  /** Every location the router has been at, in order. */
  seen: string[]
}

/** `settle` mounts the real shell, whose stage reports settling; otherwise UrlSync runs alone and never writes. */
function renderAt(path: string, settle = true, withAppShell = false): RouterProbe {
  const probe = { seen: [] } as unknown as RouterProbe
  function Probe() {
    probe.navigate = useNavigate()
    const location = useLocation()
    const type = useNavigationType()
    // A navigation renders as a transition that can stay pending or be dropped, so only committed locations count.
    useLayoutEffect(() => {
      probe.state = { location, type }
      const href = location.pathname + location.search + location.hash
      if (probe.seen[probe.seen.length - 1] !== href) probe.seen.push(href)
    })
    return null
  }
  const element = settle ? (
    <WorkspaceShell assistant={() => null} home={() => null} />
  ) : (
    <>
      <UrlSync />
      <Stage empty={null} />
    </>
  )
  const page = <Route path="/projects/:projectId/*" element={element} />
  renderApp(
    <>
      <Probe />
      {!withAppShell && <ShortcutHost />}
      <Routes>{withAppShell ? <Route element={<AppShell />}>{page}</Route> : page}</Routes>
    </>,
    { route: path, stub: fetchStub, auth: { version: { runs_enabled: runsEnabled } } },
  )
  return probe
}

const NET = { kind: "network" as const, path: "n1", projectId: "A" }
const SECOND = { kind: "network" as const, path: "n2", projectId: "A" }
const hashOf = (...descs: (typeof NET | typeof SECOND)[]) => {
  const s = useLayoutStore.getState()
  s.setActiveProject("A")
  for (const d of descs) s.open(d)
  return encodeLayout(useLayoutStore.getState().projects.A.history.present)!
}
const press = (key: string, init: KeyboardEventInit = {}) =>
  act(() => {
    window.dispatchEvent(
      new KeyboardEvent("keydown", {
        key,
        ...(isMac ? { metaKey: true } : { ctrlKey: true }),
        bubbles: true,
        ...init,
      }),
    )
  })

describe("workspace page routing", () => {
  it("treats the withdrawn overview route as unknown: a toast, the URL and the stage kept", async () => {
    const router = renderAt("/projects/A")
    await act(async () => {
      await router.navigate("/projects/A/overview")
    })
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This link could not be opened"))
    expect(router.state.location.pathname).toBe("/projects/A/overview")
  })

  it("toasts for an unknown subpath and opens nothing", async () => {
    const router = renderAt("/projects/A/no-such-tab")
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This link could not be opened"))
    expect(stageKeys()).toEqual([])
    expect(router.state.location.pathname).toBe("/projects/A/no-such-tab")
  })

  it("opens a single-entity link and normalises the address to the layout form after settling", async () => {
    const router = renderAt("/projects/A/networks/n1")

    await within(editorTabStrip()).findByRole("tab")
    expect(stageKeys()).toEqual([expect.stringContaining("n1")])
    await waitFor(() => expect(router.state.location.hash).toMatch(/^#v2\//))
    expect(router.state.location.pathname).toBe("/projects/A")
    expect(router.state.type).toBe("REPLACE")
  })

  /** Two finished runs, each with a job writing data/costs.csv. */
  function routeCostsRuns() {
    for (const [run, rule] of [
      ["r1", "solve"],
      ["r2", "resolve"],
    ]) {
      fetchStub.route(`/api/v1/runs/${run}`, () => ({ ...RUN, id: run, status: "COMPLETED" }))
      fetchStub.route(`/api/v1/runs/${run}/jobs`, () => ({
        jobs: [{ snakemake_job_id: 1, rule, inputs: [], outputs: ["data/costs.csv"] }],
        rules: [],
        rulegraph: null,
      }))
    }
    fetchStub.route("/api/v1/projects/A/run-file", () => ({ kept: false, differs: false }))
  }

  it("opens one file tab for links from different runs", async () => {
    routeCostsRuns()
    const router = renderAt("/projects/A/files/data/costs.csv?run=r1")
    await within(editorTabStrip()).findByRole("tab", { name: /costs\.csv/ })

    await act(() => router.navigate("/projects/A/files/data/costs.csv?run=r2"))

    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A"))
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1)
  })

  it("updates the run context when a second run opens the same file", async () => {
    routeCostsRuns()
    const router = renderAt("/projects/A/files/data/costs.csv?run=r1")
    expect(await screen.findByRole("link", { name: "solve (job 1)" })).toBeInTheDocument()
    // The settle write would replace a navigation that beat it.
    await waitFor(() => expect(router.state.location.pathname).toBe("/projects/A"))

    await act(() => router.navigate("/projects/A/files/data/costs.csv?run=r2"))

    expect(await screen.findByRole("link", { name: "resolve (job 1)" })).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "solve (job 1)" })).not.toBeInTheDocument()
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1)
  })

  it("focuses the figure a file link names", async () => {
    renderAt("/projects/A/files/data/costs.csv?item=file-bars")

    await waitFor(() =>
      expect(document.getElementById("board-file-bars")).toHaveAttribute("data-ringed"),
    )
  })

  it("does not write before the stage has settled", async () => {
    const router = renderAt("/projects/A/networks/n1", false)

    await within(editorTabStrip()).findByRole("tab")
    // Nothing reports settling here, so the entry link stays as it was.
    expect(router.state.location.pathname).toBe("/projects/A/networks/n1")
    expect(router.state.location.hash).toBe("")
  })

  it("skips a layout change that encodes to the address it already has", async () => {
    const router = renderAt("/projects/A/networks/n1")
    await waitFor(() => expect(router.state.location.hash).toMatch(/^#v2\//))
    const before = router.seen.length
    const { hash, key } = router.state.location

    // A new layout object with the same encoding: nothing to write.
    act(() => {
      useLayoutStore.setState((s) => {
        const slice = activeSlice(s)!
        const id = s.activeProjectId!
        const present = structuredClone(slice.history.present)
        return {
          projects: { ...s.projects, [id]: { ...slice, history: { ...slice.history, present } } },
        }
      })
    })
    await act(async () => {})

    expect(router.seen).toHaveLength(before)
    expect(router.state.location.hash).toBe(hash)
    // A redundant replace to the same href would still mint a new location key.
    expect(router.state.location.key).toBe(key)
  })

  it("leaves the address alone mid-drag and writes it once at drag end", async () => {
    const hash = (() => {
      const s = useLayoutStore.getState()
      s.setActiveProject("A")
      s.open(NET)
      s.open(SECOND)
      s.newGroup(refOf(SECOND), "right", null)
      return encodeLayout(activeSlice(useLayoutStore.getState())!.history.present)!
    })()
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    groups.props.length = 0
    const router = renderAt(`/projects/A${hash}`)
    await waitFor(() => expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1))
    await waitFor(() => expect(groups.props.length).toBeGreaterThan(0))
    // Let the entry location settle before dragging.
    await act(async () => {})
    const before = router.seen.length
    const entry = router.state.location.hash

    // Mid-drag, the group reports live sizes only to a live handler. The stage passes none,
    // so nothing reaches the store or the address before drag end.
    const group = groups.props.at(-1)!
    const ids = Object.keys(
      (group as { defaultLayout?: Record<string, number> }).defaultLayout ?? {},
    )
    expect(ids).toHaveLength(2)
    expect(group.onLayoutChange).toBeUndefined()
    expect(router.seen).toHaveLength(before)
    expect(router.state.location.hash).toBe(entry)

    act(() => group.onLayoutChanged?.({ [ids[0]]: 20, [ids[1]]: 80 }, { isUserInteraction: true }))
    await waitFor(() => expect(router.state.location.hash).not.toBe(entry))
    expect(router.seen).toHaveLength(before + 1)
    expect(router.state.type).toBe("REPLACE")
  })

  it("applies a layout link as a replacement and undo restores the previous layout", async () => {
    fetchStub.route("/api/v1/runs/r1", { ...RUN_DETAIL, id: "r1", project_id: "A" })
    const hash = hashOf(NET, SECOND)
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    const router = renderAt("/projects/A")
    await waitFor(() => expect(useLayoutStore.getState().activeProjectId).toBe("A"))

    await act(async () => {
      await router.navigate(`/projects/A${hash}`)
    })

    await waitFor(() => expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(2))
    expect(stageKeys()).toHaveLength(2)

    press("z")
    await waitFor(() => expect(stageKeys()).toHaveLength(0))
    // The undone layout is written back to the address.
    await waitFor(() => expect(router.seen.at(-1)).toBe("/projects/A"))

    press("z", { shiftKey: true })
    await waitFor(() => expect(stageKeys()).toHaveLength(2))
  })

  it("leaves the stage alone and toasts on a malformed layout link", async () => {
    const router = renderAt("/projects/A/networks/n1")
    await within(editorTabStrip()).findByRole("tab")
    await waitFor(() => expect(router.state.location.hash).toMatch(/^#v2\//))
    const before = stageKeys()

    await act(async () => {
      await router.navigate("/projects/A#v1/h(((")
    })

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith("This layout link could not be read"),
    )
    expect(stageKeys()).toEqual(before)
    // The unreadable address is not overwritten by the layout that is still showing.
    expect(router.state.location.hash).toBe("#v1/h(((")
  })

  it("asks before a layout link closes a dirty tab, keeping stage and address meanwhile", async () => {
    const router = renderAt("/projects/A/networks/n1")
    await within(editorTabStrip()).findByRole("tab")
    await waitFor(() => expect(router.state.location.hash).toMatch(/^#v2\//))
    act(() => markDirty(NET))
    const before = stageKeys()
    const link = encodeLayout({
      groups: [
        {
          id: "g1",
          tabs: [{ ref: refOf(SECOND), pinned: false, byAssistant: false }],
          active: 0,
          size: 100,
        },
      ],
    })!

    await act(async () => {
      await router.navigate(`/projects/A${link}`)
    })

    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab", mode: "replace" })
    expect(stageKeys()).toEqual(before)
    expect(router.state.location.hash).toBe(link)
    useDialogStore.setState({ open: null })
  })

  it("keeps an unreadable link into another project instead of overwriting it", async () => {
    routeProject(fetchStub, { ...PROJECT, id: "B", name: "Beta", effective_role: "owner" })
    const router = renderAt("/projects/A/networks/n1")
    await within(editorTabStrip()).findByRole("tab")
    await waitFor(() => expect(router.state.location.hash).toMatch(/^#v2\//))

    await act(async () => {
      await router.navigate("/projects/B/no-such-tab")
    })

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This link could not be opened"))
    await act(async () => {})
    expect(router.state.location.pathname).toBe("/projects/B/no-such-tab")
  })

  it("keeps the persisted layout on the bare project route", async () => {
    useLayoutStore.getState().setActiveProject("A")
    useLayoutStore.getState().open(NET)
    renderAt("/projects/A")

    await within(editorTabStrip()).findByRole("tab")
    expect(stageKeys()).toHaveLength(1)
  })

  it("applies an older layout hash reached by Back as a link, which undo reverses", async () => {
    const router = renderAt("/projects/A/networks/n1")
    await waitFor(() => expect(router.state.location.hash).toMatch(/^#v2\//))
    const first = router.state.location.hash

    const second = (() => {
      const s = useLayoutStore.getState()
      s.open(SECOND)
      return encodeLayout(s.projects.A.history.present)!
    })()
    // A real navigation pushes, so Back has an entry to return to.
    await act(async () => {
      await router.navigate(`/projects/A${second}`)
    })
    await act(async () => {
      await router.navigate(-1)
    })
    await waitFor(() => expect(router.state.location.hash).toBe(first))
    await waitFor(() => expect(stageKeys()).toHaveLength(1))
    press("z")
    await waitFor(() => expect(stageKeys()).toHaveLength(2))
  })

  it("shows not found for a project that 404s and drops its slice", async () => {
    fetchStub.route("/api/v1/projects/Z", { detail: "Project not found" }, 404)
    useLayoutStore.getState().setActiveProject("Z")
    useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "Z" })
    renderAt("/projects/Z")

    expect(await screen.findByText(/not found/i)).toBeInTheDocument()
    await waitFor(() => expect(useLayoutStore.getState().projects.Z).toBeUndefined())
    expect(localStorage.getItem("pypsa-layout") ?? "").not.toContain('"Z"')
  })

  it("lets the workspace boundary handle a project 404 beneath the app shell", async () => {
    fetchStub.route("/api/v1/projects/Z", { detail: "Project not found" }, 404)
    useLayoutStore.getState().setActiveProject("Z")
    useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "Z" })
    fetchStub.route("/api/v1/runs/", { data: [], meta: LIST_META })
    renderAt("/projects/Z", true, true)

    const link = await screen.findByRole("link", { name: "Go to projects" })
    expect(link.className).toContain("underline")
    await waitFor(() => expect(useLayoutStore.getState().projects.Z).toBeUndefined())
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument()
    expect(screen.getByRole("navigation", { name: "Rail" })).toBeInTheDocument()
  })

  it("draws one not-found page when a missing project has a remembered view", async () => {
    // Loaded up front, so the view reads the project as soon as the shell mounts.
    await import("@/features/library/ExplorerView")
    fetchStub.route("/api/v1/projects/Z", { detail: "Project not found" }, 404)
    fetchStub.route("/api/v1/runs/", { data: [], meta: LIST_META })
    useShellStore.setState({ views: { Z: "explorer" } })
    renderAt("/projects/Z", true, true)

    await screen.findByRole("heading", { name: "Page not found" })
    // Longer than the spinner's delay, so a view still loading would show it.
    await act(() => new Promise((resolve) => setTimeout(resolve, 300)))
    const view = screen.getByRole("region", { name: "Explorer" })
    expect(view.querySelector(".animate-spin")).toBeNull()
    expect(within(view).getByRole("button", { name: "Close" })).toBeInTheDocument()
    expect(screen.getAllByRole("link", { name: "Go to projects" })).toHaveLength(1)
  })

  it("shows a failed project read in one page card", async () => {
    fetchStub.route("/api/v1/projects/Z", { detail: "Database unavailable" }, 500)
    renderAt("/projects/Z")

    const retry = await screen.findByRole("button", { name: "Retry" })
    expect(retry.closest("[data-slot=shell-card]")).toBeInTheDocument()
  })

  it("resets the workspace boundary when the project changes", async () => {
    fetchStub.route("/api/v1/projects/Z", { detail: "Project not found" }, 404)
    const router = renderAt("/projects/Z")
    expect(await screen.findByText(/not found/i)).toBeInTheDocument()
    await act(() => router.navigate("/projects/A"))
    await waitFor(() => expect(screen.queryByText(/not found/i)).not.toBeInTheDocument())
  })
})

describe("undo keys", () => {
  it("do nothing while a text field has focus", async () => {
    useLayoutStore.getState().setActiveProject("A")
    useLayoutStore.getState().open(NET)
    renderAt("/projects/A", false)
    await within(editorTabStrip()).findByRole("tab")
    act(() =>
      useLayoutStore.getState().applyLink(useLayoutStore.getState().projects.A.history.present),
    )
    const input = document.createElement("input")
    document.body.appendChild(input)
    input.focus()
    const undo = vi.spyOn(useLayoutStore.getState(), "undo")

    fireEvent.keyDown(input, { key: "z", ...(isMac ? { metaKey: true } : { ctrlKey: true }) })

    expect(undo).not.toHaveBeenCalled()
    input.remove()
  })
})

describe("links naming the retired panels", () => {
  const view = () => useShellStore.getState().views.A
  const address = (router: RouterProbe) => {
    const { pathname, hash } = router.state.location
    return pathname + hash
  }

  it.each([
    ["v2", "#v2/lib.:30,net.n1"],
    ["v1", "#v1/h(lib.:30,net.n1:70)"],
  ])("opens the Explorer and applies the rest of a %s link", async (_v, hash) => {
    const router = renderAt(`/projects/A${hash}`)
    await waitFor(() => expect(address(router)).toBe("/projects/A#v2/net.n1"))
    expect(view()).toBe("explorer")
    expect(activeSlice(useLayoutStore.getState())!.history.present.groups).toHaveLength(1)
    expect(toast.error).not.toHaveBeenCalled()
  })

  const ALONE = ["#v2/lib.", "#v2/act.", "/library/", "/activity/"]

  it.each(ALONE)("keeps the stored layout behind %s alone and cleans the address", async (link) => {
    const stored = hashOf(NET)
    const router = renderAt(`/projects/A${link}`, false)
    await waitFor(() => expect(address(router)).toBe(`/projects/A${stored}`))
    expect(stageKeys()).toEqual([expect.stringContaining("n1")])
    expect(view()).toBe("explorer")
    expect(toast.error).not.toHaveBeenCalled()
  })

  it.each(ALONE)("cleans the address of %s on an empty project", async (link) => {
    const router = renderAt(`/projects/A${link}`)
    await waitFor(() => expect(address(router)).toBe("/projects/A"))
    expect(stageKeys()).toEqual([])
    expect(view()).toBe("explorer")
    expect(toast.error).not.toHaveBeenCalled()
  })

  it("keeps the address while a link asks before closing a dirty tab", async () => {
    const router = renderAt("/projects/A/networks/n1")
    await within(editorTabStrip()).findByRole("tab")
    await waitFor(() => expect(router.state.location.hash).toMatch(/^#v2\//))
    act(() => markDirty(NET))
    const before = stageKeys()

    await act(async () => {
      await router.navigate("/projects/A#v2/lib.,net.n2")
    })

    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab", mode: "replace" })
    expect(view()).toBe("explorer")
    expect(stageKeys()).toEqual(before)
    expect(router.state.location.hash).toBe("#v2/lib.,net.n2")
    useDialogStore.setState({ open: null })
  })

  it("keeps the error toast for a malformed link naming a retired panel", async () => {
    const router = renderAt("/projects/A#v2/lib.,net")
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith("This layout link could not be read"),
    )
    expect(view()).toBeUndefined()
    expect(router.state.location.hash).toBe("#v2/lib.,net")
  })
})
