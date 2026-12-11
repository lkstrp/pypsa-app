/** Render test for the explorer, one test per surface. */
import { act, cleanup, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation, useNavigate } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/stores/dialogs"
import { groupsOf, markUnseen, retain, useRenameStore, useTabStore } from "@/workspace"
import { UrlSync } from "@/workspace"
import { useMapDocStore } from "@/features/map/doc"
import { useShellStore } from "./store"
import {
  EMPTY_CONTENTS,
  LIST_META,
  NETWORK_ENTRY,
  PROJECT,
  RUN,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { SidebarExplorer } from "./SidebarExplorer"

const PROJECTS = "/api/v1/projects/"

const projectSummary = (
  id: string,
  name: string,
  effective_role: "owner" | "editor" | "viewer" = "owner",
) => ({
  id,
  name,
  effective_role,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const projectList = (
  id: string,
  name: string,
  effective_role: "owner" | "editor" | "viewer" = "owner",
) => ({
  data: [projectSummary(id, name, effective_role)],
  meta: { ...LIST_META, total: 1, count: 1 },
})

/** A ready listing entry whose record path is `path`. */
const network = (path: string, name: string, over: Partial<typeof NETWORK_ENTRY> = {}) => ({
  ...NETWORK_ENTRY,
  path,
  name,
  ...over,
})

const NETWORKS = "/api/v1/projects/A/networks"
const routeNetworks = (data: (typeof NETWORK_ENTRY)[]) => fetchStub.route(NETWORKS, { data })

/** A runs-list row of project A. */
const runRow = (
  id: string,
  configfile: string,
  created_at = "2026-01-01T00:00:00Z",
  status: (typeof RUN)["status"] = "COMPLETED",
) => ({ ...RUN, id, project_id: "A", configfile, created_at, status })

let fetchStub: FetchStub

beforeEach(() => {
  // Modality is document-wide state: start each test as if the user last pressed a key.
  document.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift" }))
  fetchStub = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: "A" })
  useShellStore.setState({ foldedKinds: [], foldedGroups: {}, pins: {} })
  useDialogStore.setState({ open: null })
  retain([])
  fetchStub.route(PROJECTS, projectList("A", "Alpha"))
  fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha"))
  fetchStub.route("/api/v1/projects/A/contents", EMPTY_CONTENTS)
  fetchStub.route(NETWORKS, { data: [] })
})

afterEach(() => {
  vi.useRealTimers()
})

function Probe() {
  const { pathname, search } = useLocation()
  return <div data-testid="path">{`${pathname}${search}`}</div>
}

const path = () => screen.getByTestId("path").textContent

function renderExplorer(initialPath = "/projects/A", expanded = true, runsEnabled = false) {
  useTabStore.setState({ activeProjectId: initialPath.match(/^\/projects\/([^/]+)/)?.[1] ?? null })
  return renderApp(
    <>
      <header>Sidebar header</header>
      <SidebarExplorer expanded={expanded} />
      <Probe />
    </>,
    { route: initialPath, stub: fetchStub, auth: { version: { runs_enabled: runsEnabled } } },
  )
}

/** The explorer with runs enabled and the given runs list for project A. */
function renderWithRuns(runs: ReturnType<typeof runRow>[]) {
  fetchStub.route("/api/v1/runs/", {
    data: runs,
    meta: { ...LIST_META, total: runs.length, count: runs.length },
  })
  return renderExplorer("/projects/A", true, true)
}

/** The title attributes of a category's rows, in DOM order, so a row order can be asserted. */
const titlesInOrder = (titles: string[]): string[] =>
  [...document.querySelectorAll("[title]")]
    .map((el) => el.getAttribute("title") ?? "")
    .filter((t) => titles.includes(t))

describe("SidebarExplorer", () => {
  it("renders a failed list as an error state inside the explorer, the header staying", async () => {
    fetchStub.route(NETWORKS, { detail: "Listing unavailable" }, 500)
    renderExplorer()

    expect(await screen.findByText("Listing unavailable")).toBeInTheDocument()
    expect(screen.getByText("Sidebar header")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
  })

  it("renders the headings in order with their counts", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    renderWithRuns([runRow("r1", "config/a.yaml")])

    await screen.findByRole("button", { name: "Runs" }) // runs_enabled arrives with the routed version
    const headings = screen.getAllByRole("button", { name: /^(Networks|Reports|Runs)$/ })
    expect(headings.map((h) => h.textContent)).toEqual(["Reports", "Networks", "Runs"])
    await screen.findByText("Net two")
    expect(screen.getByRole("button", { name: "Networks" }).parentElement).toHaveTextContent(
      "Networks2",
    )
    expect(screen.getByRole("button", { name: "Runs" }).parentElement).toHaveTextContent("Runs1")
  })

  it("hides a category's rows on a fold click without navigating", async () => {
    routeNetworks([network("n1", "Base case")])
    renderExplorer()

    await screen.findByText("Base case")
    await userEvent.click(screen.getByRole("button", { name: "Networks" }))

    expect(screen.queryByText("Base case")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Networks" })).toHaveAttribute(
      "aria-expanded",
      "false",
    )
    expect(path()).toBe("/projects/A")
  })

  describe("heading status marker", () => {
    /** The Runs heading bar, once the runs list has loaded. */
    const runsBar = async (firstRun: string) => {
      await screen.findByRole("button", { name: new RegExp(firstRun) })
      return screen.getByRole("button", { name: "Runs" }).parentElement!
    }

    it("names a running run in words and shows it on focus", async () => {
      renderWithRuns([runRow("r1", "config/a.yaml", undefined, "RUNNING")])
      const marker = within(await runsBar("a.yaml")).getByRole("status", { name: "1 running" })
      expect(marker).toHaveTextContent("1")
      expect(marker.querySelector(".animate-spin")).not.toBeNull()

      act(() => marker.focus())
      expect(await screen.findByText("1 running")).toBeInTheDocument()
    })

    it("shows a queued-only section without a spinner", async () => {
      renderWithRuns([runRow("r1", "config/a.yaml", undefined, "QUEUED")])
      const marker = within(await runsBar("a.yaml")).getByRole("status", { name: "1 queued" })
      expect(marker.querySelector(".animate-spin")).toBeNull()
    })

    it("names a failed newest run, alone and next to a running one", async () => {
      renderWithRuns([
        runRow("r1", "config/a.yaml", "2026-01-02T00:00:00Z", "FAILED"),
        runRow("r2", "config/b.yaml", "2026-01-01T00:00:00Z", "RUNNING"),
      ])
      within(await runsBar("a.yaml")).getByRole("status", { name: "1 running · Latest run failed" })
      cleanup()

      renderWithRuns([runRow("r1", "config/a.yaml", undefined, "FAILED")])
      within(await runsBar("a.yaml")).getByRole("status", { name: "Latest run failed" })
    })

    it("draws no marker on a clean history", async () => {
      renderWithRuns([runRow("r1", "config/a.yaml")])
      expect(within(await runsBar("a.yaml")).queryByRole("status")).toBeNull()
    })
  })

  it("shows a New results dot on the row of a tab with an unseen section", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "network:n1",
                  desc: { kind: "network", path: "n1", projectId: "A" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "network:n1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    markUnseen("network:n1", "results")
    renderExplorer()

    await screen.findByText("Net one")
    const row = screen.getByRole("button", { name: /net one/i })
    expect(within(row).getByRole("status")).toHaveTextContent("New results")
    const other = screen.getByRole("button", { name: /net two/i })
    expect(within(other).queryByRole("status")).toBeNull()
  })

  it("shows a New inputs dot on a run row with unseen inputs", async () => {
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "run:r1",
                  desc: { kind: "run", runId: "r1", projectId: "A" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "run:r1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    markUnseen("run:r1", "inputs")
    routeNetworks([])
    renderWithRuns([runRow("r1", "config/one.yaml")])

    const row = await screen.findByRole("button", { name: /one\.yaml/i })
    expect(within(row).getByRole("status")).toHaveTextContent("New inputs")
  })

  it("shows a New comparisons dot on a run row with unseen comparisons", async () => {
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            {
              id: "g1",
              entries: [
                {
                  key: "run:r1",
                  desc: { kind: "run", runId: "r1", projectId: "A" },
                  state: { fields: {}, scratch: {} },
                },
              ],
              activeKey: "run:r1",
            },
          ],
          focusedGroupId: "g1",
        },
      },
    })
    markUnseen("run:r1", "compare")
    routeNetworks([])
    renderWithRuns([runRow("r1", "config/one.yaml")])

    const row = await screen.findByRole("button", { name: /one\.yaml/i })
    expect(within(row).getByRole("status")).toHaveTextContent("New comparisons")
  })

  it("opens a row as a tab, and only the focused group's row carries aria-current", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two")])
    renderExplorer()

    await userEvent.click(await screen.findByText("Net one"))
    expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["network:n1"])
    expect(screen.getByRole("button", { name: /net one/i })).toHaveAttribute("aria-current", "true")
    expect(screen.getByRole("button", { name: /net two/i })).not.toHaveAttribute("aria-current")

    cleanup()
    const entry = (path: string) => ({
      key: `network:${path}`,
      desc: { kind: "network" as const, path, projectId: "A" },
      state: { fields: {}, scratch: {} },
    })
    useTabStore.setState({
      projects: {
        A: {
          groups: [
            { id: "g1", entries: [entry("n1")], activeKey: "network:n1" },
            { id: "g2", entries: [entry("n2")], activeKey: "network:n2" },
          ],
          focusedGroupId: "g2",
        },
      },
      activeProjectId: "A",
    })
    renderExplorer()
    expect(await screen.findByRole("button", { name: /net one/i })).not.toHaveAttribute(
      "aria-current",
    )
    expect(screen.getByRole("button", { name: /net two/i })).toHaveAttribute("aria-current", "true")
  })

  it("raises the delete request from the row menu and from right-click", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "owner"))
    routeNetworks([network("n1", "Base case", { origin: "upload" })])
    renderExplorer()

    const row = await screen.findByRole("button", { name: /base case/i })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    const request = { kind: "delete-network", projectId: "A", path: "n1", label: "Base case" }
    expect(useDialogStore.getState().open).toEqual(request)
    expect(groupsOf(useTabStore.getState())[0]?.entries ?? []).toEqual([])

    useDialogStore.setState({ open: null })
    await userEvent.keyboard("{Escape}")
    await userEvent.pointer({ keys: "[MouseRight]", target: row })
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    expect(useDialogStore.getState().open).toEqual(request)
  })

  it("raises the upload request from the Networks action", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    renderExplorer()

    await userEvent.click(await screen.findByRole("button", { name: "Import network" }))

    expect(useDialogStore.getState().open).toEqual({ kind: "upload-network", projectId: "A" })
  })

  // createProjectReport invalidates on the client SidebarExplorer hands it, the one renderApp mounts.
  it("creates a report from the Reports action and opens it as a tab", async () => {
    // Starting with no active project lets UrlSync create the slice, as landing on a project does.
    useTabStore.setState({ projects: {}, activeProjectId: null })
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "editor"))
    fetchStub.route(
      "/api/v1/reports/",
      {
        id: "r1",
        name: "New report",
        markdown: "",
        project_id: "A",
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      200,
    )
    renderApp(
      <Routes>
        <Route
          path="projects/:projectId/*"
          element={
            <>
              <SidebarExplorer expanded />
              <UrlSync />
            </>
          }
        />
      </Routes>,
      { route: "/projects/A", stub: fetchStub },
    )

    await userEvent.click(await screen.findByRole("button", { name: "Create report" }))

    await waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["report:r1"]),
    )
  })

  it("moves a pinned row above the separator and keeps the pin across a rehydrate", async () => {
    routeNetworks([network("n1", "Net one"), network("n2", "Net two"), network("n3", "Net three")])
    renderExplorer()
    await screen.findByText("Net one")
    expect(screen.queryByRole("separator")).not.toBeInTheDocument()

    await userEvent.click(
      within(screen.getByTitle("Net three")).getByRole("button", { name: "Pin" }),
    )

    expect(titlesInOrder(["Net one", "Net two", "Net three"])).toEqual([
      "Net three",
      "Net one",
      "Net two",
    ])
    expect(screen.getAllByRole("separator")).toHaveLength(1)

    const persisted = localStorage.getItem("pypsa-sidebar")!
    useShellStore.setState({ pins: {} })
    localStorage.setItem("pypsa-sidebar", persisted)
    await act(() => useShellStore.persist.rehydrate())
    expect(titlesInOrder(["Net one", "Net two", "Net three"])[0]).toBe("Net three")
  })

  it("fills a hovered run's network and fades the others", async () => {
    routeNetworks([
      network("n1", "Net one", { run_id: "r1" }),
      network("n2", "Net two", { run_id: null }),
    ])
    renderWithRuns([runRow("r1", "config/one.yaml")])
    await screen.findByText("Net one")
    await screen.findByTitle(/one.yaml/)

    await userEvent.hover(screen.getByTitle(/one.yaml/))

    expect(screen.getByTitle("Net one")).toHaveAttribute("data-link", "fill")
    expect(screen.getByTitle("Net two")).toHaveAttribute("data-link", "fade")
  })

  it("renders nothing collapsed or off a project route", async () => {
    routeNetworks([network("n1", "Base case")])
    const { container } = renderExplorer("/projects/A", false)
    await waitFor(() => expect(container.querySelector("[role='group']")).toBeNull())
    cleanup()

    const off = renderExplorer("/")
    await waitFor(() => expect(off.container.querySelector("[role='group']")).toBeNull())
  })

  it("shows none of the previous project's runs after a project switch", async () => {
    fetchStub.route("/api/v1/projects/B/contents", EMPTY_CONTENTS)
    fetchStub.route("/api/v1/projects/B/networks", { data: [] })
    fetchStub.route("/api/v1/projects/B", { ...PROJECT, id: "B", name: "Beta" })
    fetchStub.route("/api/v1/runs/", {
      data: [runRow("r1", "config/a.yaml")],
      meta: { ...LIST_META, total: 1, count: 1 },
    })
    // B's runs never answer, so only a placeholder could fill its list.
    const stubbed = globalThis.fetch
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.url
      const filter = new URL(url, "http://x").searchParams.get("filter_q") ?? ""
      return filter.includes('"B"') ? new Promise(() => {}) : stubbed(input, init)
    })
    function Switch() {
      const navigate = useNavigate()
      return (
        <button
          type="button"
          onClick={() => {
            useTabStore.setState({ activeProjectId: "B" })
            navigate("/projects/B")
          }}
        >
          go
        </button>
      )
    }
    renderApp(
      <>
        <SidebarExplorer expanded />
        <Switch />
      </>,
      { route: "/projects/A", stub: fetchStub, auth: { version: { runs_enabled: true } } },
    )
    await screen.findByText("a.yaml")

    await userEvent.click(screen.getByRole("button", { name: "go" }))

    await waitFor(() => expect(screen.queryByText("a.yaml")).not.toBeInTheDocument())
  })

  describe("run groups", () => {
    const RUN_NETWORKS = [
      network("results/networks/a.nc", "Net a", { run_id: "r1" }),
      network("results/networks/b.nc", "Net b", { run_id: "r2" }),
    ]
    /** The group header button of a run, not its row in the Runs category. */
    const header = (label: RegExp) =>
      screen.getAllByRole("button", { name: label }).find((b) => b.hasAttribute("aria-expanded"))!

    /** Waits for the runs list: until it lands the groups are not built from it. */
    const headerReady = (label: RegExp) => waitFor(() => expect(header(label)).toBeInTheDocument())

    it("folds and unfolds a run group on a header click, and keeps it across a rehydrate", async () => {
      routeNetworks(RUN_NETWORKS)
      renderWithRuns([runRow("r1", "config/one.yaml"), runRow("r2", "config/two.yaml")])
      await headerReady(/one.yaml/)
      await screen.findByText("Net a")
      // The newest run's group is open, the older one folded.
      expect(screen.queryByText("Net b")).not.toBeInTheDocument()

      await userEvent.click(header(/two.yaml/))
      expect(screen.getByText("Net b")).toBeInTheDocument()
      await userEvent.click(header(/one.yaml/))
      expect(screen.queryByText("Net a")).not.toBeInTheDocument()
      expect(header(/one.yaml/)).toHaveAttribute("aria-expanded", "false")

      const persisted = localStorage.getItem("pypsa-sidebar")!
      useShellStore.setState({ foldedGroups: {} })
      localStorage.setItem("pypsa-sidebar", persisted)
      await act(() => useShellStore.persist.rehydrate())
      expect(screen.queryByText("Net a")).not.toBeInTheDocument()
      expect(screen.getByText("Net b")).toBeInTheDocument()
    })

    it("expands the more row on click", async () => {
      routeNetworks([
        network("results/networks/a.nc", "Net a", { run_id: "r1" }),
        network("resources/networks/m1.nc", "Mid one", { run_id: "r1" }),
        network("resources/networks/m2.nc", "Mid two", { run_id: "r1" }),
      ])
      renderWithRuns([runRow("r1", "config/one.yaml")])
      await headerReady(/one.yaml/)
      await screen.findByText("Net a")
      expect(screen.queryByText("Mid one")).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole("button", { name: "2 more" }))

      expect(screen.getByText("Mid one")).toBeInTheDocument()
      expect(screen.getByText("Mid two")).toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "2 more" })).not.toBeInTheDocument()
    })

    it("opens the run tab from the header's context menu", async () => {
      routeNetworks(RUN_NETWORKS)
      renderWithRuns([runRow("r1", "config/one.yaml"), runRow("r2", "config/two.yaml")])
      await headerReady(/one.yaml/)
      await screen.findByText("Net a")

      await userEvent.pointer({ keys: "[MouseRight]", target: header(/one.yaml/) })
      await userEvent.click(await screen.findByRole("menuitem", { name: "Open run" }))

      await waitFor(() =>
        expect(groupsOf(useTabStore.getState())[0].entries.map((e) => e.key)).toEqual(["run:r1"]),
      )
    })

    it("renders no network rows before the runs list resolves", async () => {
      routeNetworks(RUN_NETWORKS)
      const stubbed = globalThis.fetch
      vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.url
        return url.includes("/api/v1/runs/") ? new Promise(() => {}) : stubbed(input, init)
      })
      renderExplorer("/projects/A", true, true)
      await screen.findByRole("button", { name: "Networks" })
      // Let the networks listing land; only the runs list stays pending.
      await act(() => new Promise((r) => setTimeout(r, 50)))

      expect(screen.queryByText("Net a")).not.toBeInTheDocument()
    })
  })
})

describe("inline rename of an explorer row", () => {
  const mapItem = {
    id: "m1",
    name: "Plan",
    project_id: "A",
    created_at: "2026-01-01T00:00:00",
    updated_at: "2026-01-01T00:00:00",
  }
  const puts = () => fetchStub.requests.filter((r) => r.method === "PUT")
  const rename = (where: "row" | "tab", kind: "map" | "network" = "map", key = "m1") =>
    act(() => useRenameStore.getState().startRename({ kind, key, where }))

  beforeEach(() => {
    useRenameStore.setState(useRenameStore.getInitialState())
    fetchStub.route("/api/v1/maps/", () => [mapItem])
    fetchStub.route("/api/v1/maps/m1", (req: { method: string }) =>
      req.method === "PUT" ? { ...mapItem, spec: {}, name: "Renamed" } : { ...mapItem, spec: {} },
    )
  })

  it("edits the row and Enter renames the map", async () => {
    renderExplorer()
    await screen.findByText("Plan")
    rename("row")

    const input = await screen.findByRole("textbox", { name: /rename/i })
    expect(input).toHaveValue("Plan")
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed{Enter}")

    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0].body).toMatchObject({ name: "Renamed", updated_at: mapItem.updated_at })
    expect(useRenameStore.getState().renaming).toBeNull()
    expect(screen.queryByRole("textbox")).toBeNull()
  })

  it("routes a row rename through the open map's draft instead of a second PUT", async () => {
    useMapDocStore.setState({
      drafts: {
        m1: {
          name: "Plan",
          spec: { version: 1, layers: [] },
          token: "2026-01-01T00:00:00",
          dirty: false,
          saving: false,
        },
      },
    })
    renderExplorer()
    await screen.findByText("Plan")
    rename("row")
    const input = await screen.findByRole("textbox", { name: /rename/i })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed{Enter}")

    await waitFor(() => expect(useMapDocStore.getState().drafts.m1?.name).toBe("Renamed"))
    expect(useMapDocStore.getState().drafts.m1?.dirty).toBe(true)
    expect(puts()).toHaveLength(0)
    useMapDocStore.setState(useMapDocStore.getInitialState())
  })

  it("Escape and an unchanged value rename nothing", async () => {
    renderExplorer()
    await screen.findByText("Plan")
    rename("row")
    await userEvent.type(await screen.findByRole("textbox", { name: /rename/i }), "x{Escape}")
    rename("row")
    await userEvent.type(await screen.findByRole("textbox", { name: /rename/i }), "{Enter}")

    expect(screen.queryByRole("textbox")).toBeNull()
    expect(puts()).toHaveLength(0)
  })

  it("leaves the row alone when the rename is on the tab", async () => {
    renderExplorer()
    await screen.findByText("Plan")
    rename("tab")
    expect(screen.queryByRole("textbox")).toBeNull()
  })

  it("never edits a row of a kind that cannot rename", async () => {
    routeNetworks([network("n1", "Base case")])
    renderExplorer()
    await screen.findByText("Base case")
    rename("row", "network", "n1")
    expect(screen.queryByRole("textbox")).toBeNull()
  })
})

describe("the Maps section", () => {
  const mapItem = {
    id: "m1",
    name: "Plan",
    project_id: "A",
    created_at: "2026-01-01T00:00:00",
    updated_at: "2026-01-01T00:00:00",
  }
  const posts = () => fetchStub.requests.filter((r) => r.method === "POST")

  beforeEach(() => {
    useRenameStore.setState(useRenameStore.getInitialState())
  })

  it("shows one muted 'No maps yet · Create map' row for an empty project", async () => {
    renderExplorer()
    expect(await screen.findByText(/No maps yet/)).toBeInTheDocument()
    expect(screen.getAllByRole("button", { name: "Create map" })).toHaveLength(2)
    expect(screen.queryByText("Map 0")).toBeNull()
  })

  it("shows viewers 'No maps yet' only", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    renderExplorer()
    expect(await screen.findByText(/No maps yet/)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Create map" })).toBeNull()
  })

  it("creates 'Untitled map', opens it and starts the tab rename from the empty row", async () => {
    fetchStub.route("/api/v1/maps/", (req: { method: string }) =>
      req.method === "POST" ? { ...mapItem, id: "m2", name: "Untitled map", spec: {} } : [],
    )
    renderExplorer()
    const empty = (await screen.findByText(/No maps yet/)).closest("div")!
    await userEvent.click(within(empty).getByRole("button", { name: "Create map" }))

    await waitFor(() => expect(posts()).toHaveLength(1))
    expect(posts()[0].body).toMatchObject({ project_id: "A", name: "Untitled map" })
    await waitFor(() =>
      expect(groupsOf(useTabStore.getState())[0]?.entries.map((e) => e.key)).toEqual(["map:m2"]),
    )
    expect(useRenameStore.getState().renaming).toEqual({ kind: "map", key: "m2", where: "tab" })
  })

  it("offers the same Create map action as the header plus", async () => {
    fetchStub.route("/api/v1/maps/", (req: { method: string }) =>
      req.method === "POST" ? { ...mapItem, id: "m2", name: "Untitled map", spec: {} } : [mapItem],
    )
    renderExplorer()
    await screen.findByText("Plan")
    await userEvent.click(screen.getByRole("button", { name: "Create map" }))
    await waitFor(() => expect(posts()).toHaveLength(1))
  })

  it("renames from the row menu, starting the row rename", async () => {
    fetchStub.route("/api/v1/maps/", () => [mapItem])
    renderExplorer()
    const row = await screen.findByRole("button", { name: /plan/i })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    expect(useRenameStore.getState().renaming).toEqual({ kind: "map", key: "m1", where: "row" })
  })

  it("Duplicate posts and opens nothing", async () => {
    fetchStub.route("/api/v1/maps/", () => [mapItem])
    fetchStub.route(
      "/api/v1/maps/m1/duplicate",
      { ...mapItem, id: "m3", name: "Plan copy", spec: {} },
      200,
    )
    renderExplorer()
    const row = await screen.findByRole("button", { name: /plan/i })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Duplicate" }))
    await waitFor(() =>
      expect(posts().map((r) => r.url)).toEqual([expect.stringContaining("/m1/duplicate")]),
    )
    expect(groupsOf(useTabStore.getState())[0]?.entries ?? []).toEqual([])
  })

  it("Delete asks to confirm", async () => {
    fetchStub.route("/api/v1/maps/", () => [mapItem])
    renderExplorer()
    const row = await screen.findByRole("button", { name: /plan/i })
    await userEvent.click(await within(row).findByRole("button", { name: "Row actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))
    expect(useDialogStore.getState().open).toEqual({ kind: "delete-map", id: "m1", label: "Plan" })
  })

  it("gives viewers no row menu", async () => {
    fetchStub.route("/api/v1/projects/A", projectSummary("A", "Alpha", "viewer"))
    fetchStub.route("/api/v1/maps/", () => [mapItem])
    renderExplorer()
    const row = await screen.findByRole("button", { name: /plan/i })
    expect(within(row).queryByRole("button", { name: "Row actions" })).toBeNull()
  })
})
