/**
 * The route table is the app's public address space. The redirects, the root
 * and the bare admin path are contracts with bookmarks, so they are pinned here.
 */
import type { ReactNode } from "react"
import type { QueryClient } from "@tanstack/react-query"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation, useNavigationType } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useLastSettingsSection } from "@/features/settings"
import { projectsQuery } from "@/lib/api/queries"
import { useDialogStore } from "@/lib/stores/dialogs"
import { DEFAULT_FRAME, useLayoutStore } from "@/workspace"
import { seedTabs } from "@/workspace/layout/test-support"
import {
  consoleJson,
  editorTabStrip,
  EMPTY_CONTENTS,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  LIST_META,
  ME,
  PROJECT,
  renderApp,
  RUN,
  RUN_JOBS,
  stubFetch,
  testQueryClient,
  VERSION,
  type FetchStub,
} from "@/test/query-harness"
import { resetEvidenceForTests, snapshotEvidence } from "@/lib/evidence"
import { AppRoutes } from "./App"
// Warm the lazy page chunks. A redirect only commits once its target chunk has
// loaded, and vitest's on-demand transform would blow the waitFor budget.
import "@/features/projects/ProjectsPage"
import "@/workspace/WorkspaceShell"
import "@/features/runs/RunPage"
import "@/features/runs/sections"
import "@/features/settings/SettingsDialog"
import "@/test/jsdom-shims"

// jsdom measures every rect as zero, so the real group's pointer hit-test would swallow a click
// anywhere, pull focus off the column's composer and eat the typing. Plain boxes stand in.
vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  ResizablePanel: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  ResizableHandle: () => <div role="presentation" />,
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  document.title = "PyPSA App"
  // An open dialog leaves the page behind it inert, so none carries over.
  useDialogStore.setState({ open: null })
  useLastSettingsSection.setState({ last: null })
})

function LocationProbe() {
  const { pathname, search } = useLocation()
  const navType = useNavigationType()
  return (
    <>
      <div data-testid="location">{pathname + search}</div>
      <div data-testid="navtype">{navType}</div>
    </>
  )
}

const setup = (path: string, extra?: (http: FetchStub) => void, client?: QueryClient) => {
  http.route("/api/v1/version/", { ...VERSION, agent: "unconfigured" })
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/reports/", [])
  http.route("/api/v1/maps/", [])
  http.route("/api/v1/agent/sessions/", [])
  http.route("/api/v1/agent/topics", [])
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route("/api/v1/models/", { default_model: "alpha", models: [] })
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/projects/p2/networks", { data: [] })
  http.route("/api/v1/runs/j1/jobs", RUN_JOBS)
  http.route("/api/v1/projects/p1/networks/components/Carrier", {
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
  http.route("/api/v1/projects/p1/networks/map", EMPTY_MAP_GEO)
  http.route("/api/v1/projects/p1/networks/map/sources", EMPTY_MAP_SOURCES)
  // A network tab opens on Results: an empty board for it to read.
  http.route("/api/v1/projects/p1/boards/network", {
    scope_kind: "network",
    scope_id: "networks/n1.record",
    name: "n1",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  // A run tab watches its Inputs and Compare boards: empty ones for it to read.
  http.route("/api/v1/projects/p1/boards/compare", {
    scope_kind: "compare",
    scope_id: RUN_ID,
    name: "run",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  http.route("/api/v1/projects/p1/boards/run", {
    scope_kind: "run",
    scope_id: RUN_ID,
    name: "run",
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
  })
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })
  http.route("/api/v1/projects/p1", { ...PROJECT, id: "p1" })
  http.route("/api/v1/projects/p2", { ...PROJECT, id: "p2" })
  http.route("/api/v1/projects/p1/contents", EMPTY_CONTENTS)
  http.route("/api/v1/projects/p1/workflow", {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: "0123456789abcdef",
    branch: "main",
  })
  extra?.(http)

  return renderApp(
    <>
      <AppRoutes />
      <LocationProbe />
    </>,
    { stub: http, route: path, client },
  ).client
}

const location = () => screen.getByTestId("location").textContent

describe("AppRoutes", () => {
  it("records the pathname in the route history", async () => {
    resetEvidenceForTests()
    setup("/nonsense")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(snapshotEvidence().recent_routes).toEqual(["/nonsense"])
  })

  it("sends the root to the projects list when there are projects", async () => {
    setup("/", (h) => {
      h.route("/api/v1/projects/", {
        data: [projectRow("p1", "Acme")],
        meta: { ...LIST_META, total: 1, count: 1 },
      })
    })
    await waitFor(() => expect(location()).toBe("/projects"))
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument()
  })

  it("sends the root to /projects/new with zero projects", async () => {
    setup("/")
    await waitFor(() => expect(location()).toBe("/projects/new"))
  })

  it("says so on the withdrawn networks list route", async () => {
    setup("/networks")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/networks")
  })

  it("says so on the withdrawn standalone network route", async () => {
    setup("/networks/n1")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/networks/n1")
  })

  it("mounts the workspace under a project, Home on the empty stage beside the column", async () => {
    setup("/projects/p1")
    expect(await screen.findByText(/ask your admin to enable a model/i)).toBeInTheDocument()
    expect(location()).toBe("/projects/p1")
  })

  it("says so on the withdrawn reports page", async () => {
    setup("/reports")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })

  it("says so on the withdrawn assistant page", async () => {
    setup("/assistant")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })

  it("sends the bare admin path to its first resource", async () => {
    setup("/admin")
    await waitFor(() => expect(location()).toBe("/admin/users"))
  })

  it("says so on a path nothing matches, keeping the URL", async () => {
    setup("/nonsense")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/nonsense")
  })

  it("titles a path nothing matches", async () => {
    setup("/nonsense")
    await waitFor(() => expect(document.title).toBe("Not found · PyPSA App"))
  })

  it("says so on the withdrawn standalone run route", async () => {
    setup("/runs/j1")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
    expect(location()).toBe("/runs/j1")
  })

  it("says so on the withdrawn runs list route", async () => {
    setup("/runs")
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })
})

describe("AppRoutes global pages", () => {
  const oneProject = (h: FetchStub) =>
    h.route("/api/v1/projects/", {
      data: [projectRow("p1", "Acme")],
      meta: { ...LIST_META, total: 1, count: 1 },
    })

  it("renders the projects list with one New project button and no assistant column", async () => {
    setup("/projects", oneProject)
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument()
    expect(await screen.findByText("Acme")).toBeInTheDocument()
    expect(screen.getAllByRole("button", { name: "New project" })).toHaveLength(1)
    expect(screen.queryByRole("button", { name: /create project/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("combobox", { name: "Model" })).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/ask/i)).not.toBeInTheDocument()
  })

  it("renders Admin without the assistant column or a composer", async () => {
    setup("/admin/users", (h) => {
      h.route("/api/v1/auth/me", { ...ME, role: "admin" })
      h.route("/api/v1/admin/users", { data: [], meta: { ...LIST_META, limit: 200 } })
    })
    expect(await screen.findByRole("button", { name: "Create user" })).toBeInTheDocument()
    expect(screen.queryByTestId("assistant-header")).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/ask about your networks/i)).not.toBeInTheDocument()
  })

  it("redirects /projects to /projects/new with zero projects", async () => {
    setup("/projects")
    await waitFor(() => expect(location()).toBe("/projects/new"))
    expect(screen.getByTestId("navtype").textContent).toBe("REPLACE")
  })

  it("shows no empty list before the zero-projects redirect", async () => {
    let answer: () => void = () => {}
    const lookup = new Promise<void>((resolve) => (answer = resolve))
    setup("/projects", (h) =>
      h.route("/api/v1/projects/", async (r: { url: string }) => {
        if (new URL(r.url).searchParams.get("limit") === "100") await lookup
        return { data: [], meta: LIST_META }
      }),
    )
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === "/api/v1/projects/")).toHaveLength(2),
    )
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(screen.queryByText("No projects")).not.toBeInTheDocument()
    answer()
    await waitFor(() => expect(location()).toBe("/projects/new"))
  })

  it("waits for the refetch before redirecting on a stale cached zero", async () => {
    const client = testQueryClient()
    const { queryKey } = projectsQuery()
    client.setQueryDefaults(queryKey, { gcTime: Infinity })
    client.setQueryData(queryKey, { data: [], meta: LIST_META })
    await client.invalidateQueries({ queryKey, refetchType: "none" })
    let answer: () => void = () => {}
    const lookup = new Promise<void>((resolve) => (answer = resolve))
    setup(
      "/projects",
      (h) =>
        h.route("/api/v1/projects/", async () => {
          await lookup
          return { data: [projectRow("p1", "Acme")], meta: { ...LIST_META, total: 1, count: 1 } }
        }),
      client,
    )
    await screen.findByRole("heading", { name: "Projects" })
    await waitFor(() => expect(client.isFetching({ queryKey })).toBe(1))
    expect(location()).toBe("/projects")
    answer()
    expect(await screen.findByText("Acme")).toBeInTheDocument()
    expect(location()).toBe("/projects")
  })

  it("does not redirect while the projects query errors", async () => {
    setup("/projects", (h) => h.route("/api/v1/projects/", { detail: "boom" }, 500))
    expect(await screen.findByText(/boom/i)).toBeInTheDocument()
    expect(location()).toBe("/projects")
  })

  it("shows the command bar in the title bar of /projects", async () => {
    setup("/projects")
    expect(await screen.findByText("Type a command or search…")).toBeInTheDocument()
  })

  it("renders the 404 with the path and a way back", async () => {
    setup("/nonsense")
    expect(await screen.findByText("Page not found")).toBeInTheDocument()
    expect(within(screen.getByRole("main")).getByText("/nonsense")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Go to projects" })).toHaveAttribute(
      "href",
      "/projects",
    )
  })
})

describe("AppRoutes settings paths", () => {
  it.each(["/settings", "/settings/about"])("renders NotFound at %s", async (path) => {
    setup(path)
    expect(await screen.findByText(/page not found/i)).toBeInTheDocument()
  })
})

/** A minimal project row, named for the switcher, list-endpoint shaped. */
const projectRow = (id: string, name: string) => ({
  id,
  name,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

/** The top bar's account menu, mounted only once auth resolves past the loading spinner. */
const account = () => screen.findByRole("button", { name: "Account" })

describe("AppRoutes top bar", () => {
  it("shows the top bar and no rail or entity explorer on a network route", async () => {
    setup("/projects/p1/networks/networks/n1.record", (h) => {
      h.route("/api/v1/projects/p1/networks/detail", {
        effective_role: "owner",
        name: "n1",
        origin: "upload",
        path: "networks/n1.record",
        state: "ready",
      })
      h.route("/api/v1/projects/", {
        data: [projectRow("p1", "Acme")],
        meta: { ...LIST_META, total: 1, count: 1 },
      })
    })

    await account()
    expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "PyPSA - all projects" })).toBeInTheDocument()
    for (const heading of ["Networks", "Reports"]) {
      expect(screen.queryByRole("button", { name: heading })).not.toBeInTheDocument()
    }
  })

  it("hides the project controls and the page title in the top bar off a project route", async () => {
    setup("/projects", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
    })

    await account()
    expect(document.querySelector('[data-slot="title-bar"]')).not.toHaveTextContent("All projects")
    for (const name of ["Switch project", "Undo", "Redo"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument()
    }
  })
})

/** A pinned, populated project row, detail-endpoint shaped. */
const POPULATED_PROJECT = {
  id: "p1",
  name: "Acme",
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  workflow_url: "https://github.com/PyPSA/pypsa-eur",
  workflow_sha: "0123456789abcdef",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const POPULATED_CONTENTS = {
  runs: [
    {
      id: "j1",
      workflow: "https://github.com/PyPSA/pypsa-eur",
      status: "QUEUED" as const,
      configfile: null,
      created_at: "2026-01-01T00:00:00Z",
    },
  ],
  reports: [
    {
      id: "r1",
      name: "Findings",
      slug: "report",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      network_paths: [],
    },
  ],
  sessions: [],
  other_session_count: 0,
}

describe("AppRoutes bare project route", () => {
  // A preceding suite's project route (e.g. AppRoutes rail's own
  // /projects/p1/networks/... setup) persists an open tab for p1 into the tab
  // store's localStorage-backed slice, which would otherwise make the editor
  // non-empty here and hide Home on the empty stage. Reset before
  // and after.
  const resetStores = () => {
    useLayoutStore.setState({
      projects: {},
      activeProjectId: null,
      frame: { ...DEFAULT_FRAME },
    })
    useDialogStore.setState({ open: null })
  }
  beforeEach(resetStores)
  afterEach(resetStores)

  it("shows Home on the stage beside the column for a populated project with no open tab", async () => {
    setup("/projects/p1", (h) => {
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/projects/p1/contents", POPULATED_CONTENTS)
    })

    expect(await screen.findByText(/ask your admin to enable a model/i)).toBeInTheDocument()
    const frame = within(screen.getByRole("main"))
    expect(await frame.findByRole("group", { name: /start/i })).toBeVisible()
    expect(frame.queryByRole("heading", { name: "Acme" })).not.toBeInTheDocument()
    expect(frame.getByTestId("assistant-header")).toBeInTheDocument()
    expect(frame.queryByText("https://github.com/PyPSA/pypsa-eur")).not.toBeInTheDocument()
  })

  it("keeps a half-typed message in the workspace composer across opening and closing Settings", async () => {
    setup("/projects/p1", (h) => {
      h.route("/api/v1/version/", {
        ...VERSION,
        agent: "ready",
      })
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/agent/sessions/", [])
    })
    const { default: userEvent } = await import("@testing-library/user-event")
    const composer = await screen.findByRole("textbox")
    // jsdom has no layout, so a click would be taken by the split's resize handle; focus the composer instead.
    composer.focus()
    await userEvent.type(composer, "Half a thought", { skipClick: true })

    await userEvent.click(await account())
    await userEvent.click(await screen.findByRole("menuitem", { name: "Settings" }))
    await screen.findByRole("dialog", { name: "Settings" })
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())

    expect(screen.getByRole("textbox")).toBe(composer)
    expect(composer).toHaveValue("Half a thought")
    expect(location()).toBe("/projects/p1")
  })

  it("opens /projects/new from the New project button without a POST", async () => {
    setup("/projects", (h) =>
      h.route("/api/v1/projects/", {
        data: [projectRow("p1", "Acme")],
        meta: { ...LIST_META, total: 1, count: 1 },
      }),
    )
    const { default: userEvent } = await import("@testing-library/user-event")

    await userEvent.click(await screen.findByRole("button", { name: "New project" }))

    await waitFor(() => expect(location()).toBe("/projects/new"))
    expect(http.requests.filter((r) => r.method === "POST")).toEqual([])
  })

  it("renders no overview content on the withdrawn overview route", async () => {
    setup("/projects/p1/overview", (h) => {
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/projects/p1/contents", POPULATED_CONTENTS)
    })

    // The Library's contents are the load signal; the stage shows only Home, never an overview.
    await screen.findAllByRole("button", { name: "Import network" })
    const frame = within(screen.getByRole("main"))
    expect(frame.queryByRole("heading", { name: "Acme" })).not.toBeInTheDocument()
    expect(frame.queryByText("https://github.com/PyPSA/pypsa-eur")).not.toBeInTheDocument()
    expect(location()).toBe("/projects/p1/overview")
  })
})

describe("AppRoutes mis-filed artifacts", () => {
  // An empty editor on a project route never shows a bare "not found" on its
  // own, the chat fills the whole frame there (AppRoutes bare project route
  // above). These tests preseed an open tab so the editor has something to
  // lose, which is what still surfaces the URL's own "not found". Isolated to
  // this block so it never bleeds into the run-tab tests below.
  beforeEach(() => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
  })
  afterEach(() => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
  })

  it("shows the placeholder for a report opened under the wrong project", async () => {
    setup("/projects/p2/reports/r1", (h) => {
      h.route("/api/v1/projects/p2/contents", EMPTY_CONTENTS)
      h.route("/api/v1/reports/r1", {
        id: "r1",
        name: "Findings",
        slug: "report",
        project_id: "p1",
        markdown: "",
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
    })
    // The artifact is never moved to its own project; the pane shows the placeholder.
    expect(await screen.findByText(/no longer exists/)).toBeInTheDocument()
    await waitFor(() => expect(location()).toBe("/projects/p2"))
  })

  it("shows the placeholder for a run opened under the wrong project", async () => {
    setup("/projects/p2/runs/j1", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route("/api/v1/projects/p2/contents", EMPTY_CONTENTS)
      h.route("/api/v1/projects/p2/networks", { data: [] })
      h.route("/api/v1/runs/j1", RUN)
      // The run pane reads its boards before the owner check turns it into the placeholder.
      for (const scope of ["run", "compare"]) {
        h.route(`/api/v1/projects/p2/boards/${scope}`, { detail: "Board not found" }, 404)
      }
    })
    expect(await screen.findByText(/no longer exists/)).toBeInTheDocument()
    await waitFor(() => expect(location()).toBe("/projects/p2"))
  })

  it("shows the placeholder for a network path that answers 404 and keeps the other tab", async () => {
    // A report tab is already open next to the unavailable network.
    seedTabs([{ kind: "report", reportId: "r1", projectId: "p1" }])
    setup("/projects/p1/networks/networks/n404.record", (h) => {
      h.route("/api/v1/projects/p1/networks/detail", { detail: "Network not found" }, 404)
      h.route("/api/v1/reports/r1", {
        id: "r1",
        name: "Findings",
        slug: "report",
        project_id: "p1",
        markdown: "",
        effective_role: "editor",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
    })
    expect(await screen.findByText(/no longer exists/)).toBeInTheDocument()
    expect(screen.queryByText(/network not found/i)).not.toBeInTheDocument()
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(2)
  })

  it("opens a network tab even when contents cannot be read", async () => {
    setup("/projects/p1/networks/networks/n1.record", (h) => {
      h.route("/api/v1/projects/p1/contents", { detail: "Server error" }, 500)
    })
    await waitFor(() => expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(1))
  })
})

// A literal id keeps the routes below schema-checked against RunResponse, a
// template built from RUN.id would widen to `string` and lose that.
const RUN_ID = "j1"

/** A project's contents entry for RUN. */
const runRef = (over: Partial<{ status: typeof RUN.status; configfile: string | null }> = {}) => ({
  id: RUN_ID,
  workflow: RUN.workflow,
  status: RUN.status,
  configfile: null,
  created_at: RUN.created_at,
  ...over,
})

describe("AppRoutes run page", () => {
  it("renders the run inside an editor group, its tab labelled by the config basename", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, {
        ...RUN,
        configfile: "config/test/config.validator.yaml",
      })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ configfile: "config/test/config.validator.yaml" })],
      })
    })

    // The strip tab's accessible name also carries the status glyph's label
    // ("Queued", RUN's default status), hence the regex over an exact string.
    expect(await screen.findByRole("tab", { name: /config\.validator\.yaml/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    // The section tabs wait on the run query, so they land after the strip tab.
    expect(await screen.findByRole("tab", { name: "Execution" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    // The entry link is normalised to the layout form: the path names the project only.
    await waitFor(() => expect(location()).toBe("/projects/p1"))
  })

  it("selects the Config tab from ?section=config", async () => {
    setup(`/projects/p1/runs/${RUN_ID}?section=config`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, RUN)
      h.route(`/api/v1/runs/${RUN_ID}/config`, { detail: "No config snapshot" }, 404)
      h.route(`/api/v1/runs/${RUN_ID}/config/deviations`, { detail: "none" }, 404)
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef()],
      })
    })

    expect(await screen.findByRole("tab", { name: /config/i })).toHaveAttribute(
      "aria-selected",
      "true",
    )
  })

  it("switches section on a click without touching the URL", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, status: "COMPLETED" })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ status: "COMPLETED" })],
      })
      // The Outputs section's workdir tree fetches this on mount.
      h.route("/api/v1/projects/p1/files", {
        path: "",
        at: "",
        entries: [],
        stale: false,
        source: "current",
        run_id: null,
      })
    })
    await screen.findByText(RUN.workflow)

    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))

    expect(screen.getByRole("tab", { name: /outputs/i })).toHaveAttribute("aria-selected", "true")
    // The section is view state, not part of the shared layout link.
    expect(location()).toBe("/projects/p1")
  })

  it("resolves ?section=jobs&job=1 to the Execution tab with the job picked", async () => {
    setup(`/projects/p1/runs/${RUN_ID}?section=jobs&job=1`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, status: "COMPLETED" })
      h.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
      h.route(`/api/v1/runs/${RUN_ID}/logs`, consoleJson(["line one"]))
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ status: "COMPLETED" })],
      })
    })

    expect(await screen.findByTestId("job-peek")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: /execution/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("tab", { name: /^jobs$/i })).toBeNull()
  })

  it("renders no breadcrumb on a desktop workspace, the tab strip is the header", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, RUN)
      h.route("/api/v1/projects/p1", {
        id: "p1",
        name: "Acme",
        effective_role: "owner",
        instance_visible: false,
        via_admin: false,
        path_missing: false,
        name_is_default: false,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef()],
      })
    })

    await screen.findByRole("tab", { name: /overview/i })
    expect(screen.queryByRole("navigation", { name: /breadcrumb/i })).not.toBeInTheDocument()
  })

  it("keeps the project switcher reachable on mobile run pages, named after the project", async () => {
    const width = window.innerWidth
    window.innerWidth = 500
    try {
      setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
        h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
        h.route(`/api/v1/runs/${RUN_ID}`, RUN)
        h.route("/api/v1/projects/p1", { ...PROJECT, id: "p1", name: "Acme" })
        h.route("/api/v1/projects/p1/contents", {
          ...EMPTY_CONTENTS,
          runs: [runRef()],
        })
      })
      expect(await screen.findByRole("button", { name: "Switch project" })).toHaveTextContent(
        "Acme",
      )
    } finally {
      window.innerWidth = width
    }
  })

  it("titles the tab from the run's config basename", async () => {
    setup(`/projects/p1/runs/${RUN_ID}`, (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
      h.route(`/api/v1/runs/${RUN_ID}`, {
        ...RUN,
        configfile: "config/test/config.validator.yaml",
      })
      h.route("/api/v1/projects/p1", {
        id: "p1",
        name: "Acme",
        effective_role: "owner",
        instance_visible: false,
        via_admin: false,
        path_missing: false,
        name_is_default: false,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      })
      h.route("/api/v1/projects/p1/contents", {
        ...EMPTY_CONTENTS,
        runs: [runRef({ configfile: "config/test/config.validator.yaml" })],
      })
    })

    await waitFor(() => expect(document.title).toBe("config.validator.yaml · Acme · PyPSA App"))
  })
})

describe("AppRoutes new project", () => {
  const TOPICS = [
    { id: "alpha", title: "Alpha topic", question: "What is alpha?" },
    { id: "beta", title: "Beta topic", question: "What is beta?" },
  ]
  const SESSION = {
    id: "s9",
    name: "New session",
    node_models: {},
    project_id: "p9",
    created_at: "2026-08-17T09:00:00Z",
    updated_at: "2026-08-17T09:00:00Z",
    seq: "0",
    cost: { amount: 0, currency: "EUR", unpriced: [] },
  }
  const posts = () => http.requests.filter((r) => r.method === "POST")
  const postTo = (path: string) => posts().filter((r) => r.path === path)

  /** A ready agent, topics, and the three creates a first send makes. */
  const newProject = (path = "/projects/new", agent: "ready" | "unconfigured" = "ready") =>
    setup(path, (h) => {
      h.route("/api/v1/version/", { ...VERSION, agent })
      h.route("/api/v1/agent/topics", TOPICS)
      h.route(
        "/api/v1/agent/sessions/",
        (r: { method: string }) => (r.method === "POST" ? SESSION : [SESSION]),
        200,
      )
      h.route(
        "/api/v1/agent/sessions/s9",
        {
          ...SESSION,
          messages: [
            {
              id: "m9",
              role: "user",
              parts: { version: 1, parts: [{ type: "text", text: "Hello" }] },
              parts_seq: "0",
              active: true,
              status: "complete",
              created_at: "2026-08-17T09:00:00Z",
            },
          ],
          monitors: [],
        },
        200,
      )
      h.route("/api/v1/agent/sessions/s9/messages", { message_id: "m9" }, 200)
      h.route(
        "/api/v1/projects/",
        (r: { method: string }) =>
          r.method === "POST" ? { ...PROJECT, id: "p9" } : { data: [], meta: LIST_META },
        200,
      )
      h.route("/api/v1/projects/p9", { ...PROJECT, id: "p9" })
      h.route("/api/v1/projects/p9/networks", { data: [] })
      h.route("/api/v1/projects/p9/contents", EMPTY_CONTENTS)
    })

  it("keeps the composer when the recent-projects list fails", async () => {
    newProject()
    http.route("/api/v1/projects/", { detail: "boom" }, 500)
    expect(await screen.findByPlaceholderText(/describe a question/i)).toBeInTheDocument()
    await waitFor(() =>
      expect(http.requests.some((r) => r.path.startsWith("/api/v1/projects"))).toBe(true),
    )
    await new Promise((r) => setTimeout(r, 1500))
    expect(screen.queryByPlaceholderText(/describe a question/i)).toBeInTheDocument()
  })

  it("opens the blank state without creating anything", async () => {
    newProject()

    expect(
      await screen.findByRole("heading", {
        name: "What do you want to model?",
      }),
    ).toBeInTheDocument()
    expect(await screen.findByPlaceholderText(/describe a question/i)).toHaveFocus()
    expect(await screen.findByRole("group", { name: "Study topics" })).toBeInTheDocument()
    await waitFor(() => expect(document.title).toBe("New project · PyPSA App"))
    expect(location()).toBe("/projects/new")
    expect(posts()).toEqual([])
  })

  it("creates the project, session and message on the first send, then replaces the URL", async () => {
    newProject()
    const box = await screen.findByPlaceholderText(/describe a question/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    // Home never shows across the hand-over, from the first render of /projects/p9 on.
    const homeSeen = vi.fn()
    const watcher = new MutationObserver(() => {
      if (location() === "/projects/p9" && screen.queryByText(/ask the assistant/i)) homeSeen()
    })
    watcher.observe(document.body, { childList: true, subtree: true })
    await waitFor(() => expect(location()).toBe("/projects/p9"))
    expect(screen.getByTestId("navtype").textContent).toBe("REPLACE")
    expect(postTo("/api/v1/projects/").map((r) => r.body)).toEqual([{}])
    expect(postTo("/api/v1/agent/sessions/").map((r) => r.body)).toEqual([{ project_id: "p9" }])
    expect(postTo("/api/v1/agent/sessions/s9/messages").map((r) => r.body)).toMatchObject([
      { content: "Hello" },
    ])
    await waitFor(() =>
      expect(
        screen.queryByRole("heading", { name: "What do you want to model?" }),
      ).not.toBeInTheDocument(),
    )
    expect(await screen.findByText("Hello")).toBeInTheDocument()
    watcher.disconnect()
    expect(homeSeen).not.toHaveBeenCalled()
    expect(screen.queryByText(/ask the assistant/i)).toBeNull()
  })

  it("sends a picked tile's topic with no text", async () => {
    newProject()
    await userEvent.click(await screen.findByRole("button", { name: "Alpha topic" }))
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(location()).toBe("/projects/p9"))
    expect(postTo("/api/v1/agent/sessions/").map((r) => r.body)).toEqual([
      { project_id: "p9", topic: "alpha" },
    ])
    expect(postTo("/api/v1/agent/sessions/s9/messages").map((r) => r.body)).toMatchObject([
      { content: "" },
    ])
  })

  it("sends no topic when the picked tile is picked again", async () => {
    newProject()
    const alpha = await screen.findByRole("button", { name: "Alpha topic" })
    await userEvent.click(alpha)
    await userEvent.click(alpha)
    await userEvent.type(screen.getByPlaceholderText(/describe a question/i), "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(location()).toBe("/projects/p9"))
    expect(postTo("/api/v1/agent/sessions/").map((r) => r.body)).toEqual([{ project_id: "p9" }])
  })

  it("disables the composer and shows the setup hint with the agent unconfigured", async () => {
    newProject("/projects/new", "unconfigured")

    expect(await screen.findByPlaceholderText("No working model yet")).toBeDisabled()
    expect(screen.getByText(/ask an admin to enable a model/i)).toBeInTheDocument()
  })
})
