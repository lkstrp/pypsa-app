/**
 * The route table is the app's public address space. The redirects, the root
 * and the bare admin path are contracts with bookmarks, so they are pinned here.
 */
import type { ReactNode } from "react"
import { screen, waitFor, within } from "@testing-library/react"
import { useLocation, useNavigationType } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useLastSettingsSection } from "@/features/settings"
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

const setup = (path: string, extra?: (http: FetchStub) => void) => {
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
    { stub: http, route: path },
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

  it("sends the root to the projects list", async () => {
    setup("/")
    await waitFor(() => expect(location()).toBe("/projects"))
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
  it("renders the projects list, its header actions and the assistant column", async () => {
    setup("/projects")
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: /create project/i })).toBeInTheDocument()
    expect(await screen.findByText(/no projects yet/i)).toBeInTheDocument()
    expect(await screen.findByRole("complementary")).toBeInTheDocument()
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

/** The rail, mounted only once auth resolves past the loading spinner. */
const rail = () => screen.findByRole("navigation", { name: "Rail" })

describe("AppRoutes rail", () => {
  it("shows the project group and no entity explorer on a network route", async () => {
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

    const nav = await rail()
    for (const name of ["Home", "Library", "Activity"]) {
      expect(await within(nav).findByRole("button", { name })).toBeInTheDocument()
    }
    for (const heading of ["Networks", "Reports"]) {
      expect(screen.queryByRole("button", { name: heading })).not.toBeInTheDocument()
    }
  })

  it("hides the project group and names the page in the title bar off a project route", async () => {
    setup("/projects", (h) => {
      h.route("/api/v1/version/", { ...VERSION, runs_enabled: true })
    })

    const nav = await rail()
    await screen.findByRole("heading", { name: "All projects" })
    for (const name of ["Home", "Library", "Activity"]) {
      expect(within(nav).queryByRole("button", { name })).not.toBeInTheDocument()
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
        agent_models: ["model-a"],
      })
      h.route("/api/v1/projects/p1", POPULATED_PROJECT)
      h.route("/api/v1/agent/sessions/", [])
    })
    const { default: userEvent } = await import("@testing-library/user-event")
    const composer = await screen.findByRole("textbox")
    // jsdom has no layout, so a click would be taken by the split's resize handle; focus the composer instead.
    composer.focus()
    await userEvent.type(composer, "Half a thought", { skipClick: true })

    const nav = await rail()
    await userEvent.click(within(nav).getByRole("button", { name: "Settings" }))
    await screen.findByRole("dialog", { name: "Settings" })
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())

    expect(screen.getByRole("textbox")).toBe(composer)
    expect(composer).toHaveValue("Half a thought")
    expect(location()).toBe("/projects/p1")
  })

  it("lands Create project on the bare project route, Home and chat showing, no dialog", async () => {
    const NEW_ID = "44444444-4444-4444-4444-444444444444"
    setup("/projects", (h) => {
      h.route(`/api/v1/projects/${NEW_ID}`, {
        ...POPULATED_PROJECT,
        id: NEW_ID,
        name: "Untitled project 1",
        name_is_default: true,
      })
      h.route(`/api/v1/projects/${NEW_ID}/contents`, EMPTY_CONTENTS)
      h.route(`/api/v1/projects/${NEW_ID}/networks`, { data: [] })
    })
    const { default: userEvent } = await import("@testing-library/user-event")
    const [launcher] = await screen.findAllByRole("button", {
      name: /^create project$/i,
    })
    http.reply({
      ...POPULATED_PROJECT,
      id: NEW_ID,
      name: "Untitled project 1",
      name_is_default: true,
    })

    await userEvent.click(launcher)

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    expect(await screen.findByText(/ask your admin to enable a model/i)).toBeInTheDocument()
    const post = http.requests.find((r) => r.method === "POST" && r.path === "/api/v1/projects/")
    expect(post?.body).toEqual({ model: "alpha" })
    expect(useDialogStore.getState().open).toBeNull()
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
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
    expect(await screen.findByText("This item is unavailable")).toBeInTheDocument()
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
    expect(await screen.findByText("This item is unavailable")).toBeInTheDocument()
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
    expect(await screen.findByText("This item is unavailable")).toBeInTheDocument()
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
      expect(await screen.findByRole("button", { name: "Menu" })).toBeInTheDocument()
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
