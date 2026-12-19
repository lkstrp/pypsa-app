/** The Library and Activity flyouts over the stage, seen through the rendered shell. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Link, Route, Routes } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stageKeys } from "@/workspace/layout/test-support"
import {
  DEFAULT_FRAME,
  Stage,
  UrlSync,
  WorkspaceFrame,
  focusedPane,
  refOf,
  useLayoutStore,
} from "@/workspace"
import {
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  LIST_META,
  NETWORK_ENTRY,
  RUN,
  VERSION,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { AppShell } from "./AppShell"
import { useShellStore } from "./store"

// Capture the flyout's drag monitor; jsdom has no pointer drag.
const monitors = vi.hoisted(() => ({
  configs: [] as {
    canMonitor?: (a: never) => boolean
    onDragStart?: (a: never) => void
    onDrop?: (a: never) => void
  }[],
}))
vi.mock("@atlaskit/pragmatic-drag-and-drop/element/adapter", async (original) => {
  const actual =
    await original<typeof import("@atlaskit/pragmatic-drag-and-drop/element/adapter")>()
  return {
    ...actual,
    monitorForElements: (config: (typeof monitors.configs)[number]) => {
      monitors.configs.push(config)
      return actual.monitorForElements(config as never)
    },
  }
})

const A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const project = {
  id: A,
  name: "Alpha",
  description: null,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
}

let http: FetchStub

beforeEach(() => {
  monitors.configs.length = 0
  useShellStore.setState(useShellStore.getInitialState())
  useLayoutStore.setState({ projects: {}, activeProjectId: null, frame: { ...DEFAULT_FRAME } })
  http = stubFetch()
  http.route("/api/v1/version/", { ...VERSION, mode: "server", runs_enabled: true })
  http.route("/api/v1/auth/me", {
    id: "u1",
    username: "alice",
    role: "member",
    status: "active",
    created_at: "2025-01-01T00:00:00Z",
  })
  http.route("/api/v1/projects/", { data: [project], meta: { ...LIST_META, total: 1, count: 1 } })
  http.route(`/api/v1/projects/${A}`, project)
  http.route(`/api/v1/projects/${A}/contents`, EMPTY_CONTENTS)
  http.route(`/api/v1/projects/${A}/networks`, {
    data: [{ ...NETWORK_ENTRY, path: "n1", name: "Base case", origin: "upload" as const }],
  })
  http.route("/api/v1/runs/", {
    data: [{ ...RUN, id: "run-one", project_id: A, configfile: "config/one.yaml" }],
    meta: { ...LIST_META, total: 1, count: 1 },
  })
  // Network panes read these once opened.
  const nets = `/api/v1/projects/${A}/networks`
  http.route(`${nets}/detail`, { ...NETWORK_ENTRY, effective_role: "owner" })
  http.route(`${nets}/map`, EMPTY_MAP_GEO)
  http.route(`${nets}/map/sources`, EMPTY_MAP_SOURCES)
  http.route(`/api/v1/projects/${A}/boards/network`, {
    scope_kind: "network",
    scope_id: NETWORK_ENTRY.path,
    name: NETWORK_ENTRY.name,
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  useLayoutStore.getState().setActiveProject(A)
  useLayoutStore.getState().open({ kind: "library", projectId: A })
})

const renderShell = (path = `/projects/${A}`) =>
  renderApp(
    <Routes>
      <Route element={<AppShell />}>
        <Route
          path="projects/:projectId/*"
          element={
            <>
              <UrlSync />
              <Link to="/networks">Global page</Link>
              <WorkspaceFrame assistant={<div />}>
                <Stage empty={null} />
              </WorkspaceFrame>
            </>
          }
        />
        <Route path="networks" element={<div>networks page</div>} />
      </Route>
    </Routes>,
    { route: path, stub: http, auth: { version: { runs_enabled: true } } },
  )

const flyout = () => screen.queryByRole("complementary", { name: /flyout/i })
const open = (f: "library" | "activity") => act(() => useShellStore.getState().setFlyout(f))
const litPanes = () => document.querySelectorAll("[data-target]")

describe("Flyout", () => {
  it("opens from state and Escape closes it", async () => {
    renderShell()
    expect(flyout()).not.toBeInTheDocument()
    open("library")
    expect(await screen.findByRole("complementary", { name: "Library flyout" })).toBeVisible()
    await userEvent.keyboard("{Escape}")
    expect(flyout()).not.toBeInTheDocument()
  })

  it("opens a picked item in the target pane and stays open", async () => {
    renderShell()
    open("library")
    const panel = await screen.findByRole("complementary", { name: "Library flyout" })
    await within(panel).findByRole("button", { name: /one/ })
    await userEvent.click(await within(panel).findByRole("button", { name: /Base case/ }))
    await waitFor(() => expect(stageKeys()).toContain("network:n1"))
    expect(flyout()).toBeInTheDocument()
  })

  it("opens the surface as a tab and closes", async () => {
    renderShell()
    open("activity")
    const panel = await screen.findByRole("complementary", { name: "Activity flyout" })
    await userEvent.click(within(panel).getByRole("button", { name: "Open as a surface" }))
    expect(flyout()).not.toBeInTheDocument()
    expect(JSON.stringify(useLayoutStore.getState().projects[A]?.history.present)).toContain(
      "activity",
    )
  })

  it("lights the target pane while open and not after", async () => {
    renderShell()
    await screen.findAllByRole("tablist")
    expect(litPanes()).toHaveLength(0)
    open("library")
    await waitFor(() => expect(litPanes()).toHaveLength(1))
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(litPanes()).toHaveLength(0))
  })

  it("collapses on drag start, closes on a drop that opens and re-expands on any other", async () => {
    renderShell()
    open("library")
    const panel = await screen.findByRole("complementary", { name: "Library flyout" })
    const config = monitors.configs[monitors.configs.length - 1]
    const desc = { kind: "network", projectId: A, path: "n1" } as const
    const source = { data: { type: "entry", ref: refOf(desc), desc } }
    const drop = (data: object | null) =>
      act(() =>
        config.onDrop?.({
          source,
          location: { current: { dropTargets: data ? [{ data }] : [] } },
        } as never),
      )
    const paneId = focusedPane(useLayoutStore.getState())?.id

    act(() => config.onDragStart?.({ source } as never))
    expect(panel).toHaveAttribute("data-collapsed", "true")
    drop(null)
    expect(panel).toHaveAttribute("data-collapsed", "false")

    // Over a target, but the drop resolves to nothing, as at the pane cap.
    act(() => config.onDragStart?.({ source } as never))
    drop({ type: "center", paneId: "gone" })
    expect(panel).toHaveAttribute("data-collapsed", "false")

    act(() => config.onDragStart?.({ source } as never))
    drop({ type: "center", paneId })
    expect(flyout()).not.toBeInTheDocument()
  })

  it("lists runs in the Activity flyout", async () => {
    renderShell()
    open("activity")
    const panel = await screen.findByRole("complementary", { name: "Activity flyout" })
    expect(await within(panel).findByRole("button", { name: /one/ })).toBeInTheDocument()
  })

  it("closes on a global page", async () => {
    renderShell()
    open("library")
    await screen.findByRole("complementary", { name: "Library flyout" })
    await userEvent.click(screen.getByRole("link", { name: "Global page" }))
    await waitFor(() => expect(flyout()).not.toBeInTheDocument())
  })
})
