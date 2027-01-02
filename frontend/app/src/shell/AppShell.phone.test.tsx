/**
 * The slim bar below md, a chat and tabs switch inside a project and the rail's entries outside.
 */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { AssistantColumn, useActiveSessions } from "@/features/assistant"
import { DEFAULT_FRAME, Stage, UrlSync, WorkspaceFrame, useLayoutStore } from "@/workspace"
import {
  editorTabStrip,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  LIST_META,
  NETWORK_ENTRY,
  VERSION,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { reportDoc } from "@/test/fixtures/documents"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { components } from "@/lib/api/schema"
import { AppShell } from "./AppShell"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({
  useIsMobile: () => mobile.value,
  isMobileViewport: () => mobile.value,
}))

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const BETA = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

const SESSIONS_PATH = "/api/v1/agent/sessions/"

const project = (id: string, name: string) => ({
  id,
  name,
  description: null,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
})

const session = (id: string, name: string) => ({
  id,
  name,
  node_models: {},
  project_id: ALPHA,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
  running: false,
})

type AgentSessionView = components["schemas"]["AgentSessionView"]

/** The view the session's own route answers: the list item plus the fields only the view carries. */
const view = (
  s: ReturnType<typeof session>,
  over: Partial<AgentSessionView> = {},
): AgentSessionView => ({
  ...s,
  seq: "0",
  monitors: [],
  messages: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  ...over,
})

const viewPath = (id: string) => `/api/v1/agent/sessions/${id}`

let http: FetchStub

beforeEach(() => {
  mobile.value = false
  useActiveSessions.setState({ activeSessions: {} })
  useLayoutStore.setState({
    projects: {},
    activeProjectId: null,
    chatOnly: false,
    frame: { ...DEFAULT_FRAME },
  })
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
  window.innerWidth = 1024
})

interface SetupOptions {
  agent?: "unconfigured" | "ready"
  sessions?: ReturnType<typeof session>[]
}

const routes = ({ agent = "ready", sessions = [] }: SetupOptions = {}) => {
  http.route("/api/v1/version/", { ...VERSION, mode: "server", agent })
  http.route("/api/v1/auth/me", {
    id: "u1",
    username: "alice",
    role: "member",
    status: "active",
    created_at: "2025-01-01T00:00:00Z",
    no_limit: false,
  })
  http.route("/api/v1/projects/", {
    data: [project(ALPHA, "Alpha"), project(BETA, "Beta")],
    meta: { ...LIST_META, total: 2, count: 2 },
  })
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha"))
  http.route(`/api/v1/projects/${ALPHA}/contents`, {
    reports: [],
    runs: [],
    sessions: [],
    other_session_count: 0,
  })
  http.route(`/api/v1/projects/${ALPHA}/networks`, { data: [] })
  // The network tab the tests open mounts the real network pane.
  const nets = `/api/v1/projects/${ALPHA}/networks`
  http.route(`${nets}/detail`, { ...NETWORK_ENTRY, effective_role: "owner" })
  http.route(`${nets}/map`, EMPTY_MAP_GEO)
  http.route(`${nets}/map/sources`, EMPTY_MAP_SOURCES)
  // An empty board for the Results section a network tab opens on.
  http.route(`/api/v1/projects/${ALPHA}/boards/results`, {
    scope_kind: "results",
    scope_id: NETWORK_ENTRY.path,
    name: NETWORK_ENTRY.name,
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
    missing: [],
  })
  http.route(`${nets}/components/Carrier`, {
    columns: [],
    attributes: {},
    component: "Carrier",
    data: [],
    dtypes: {},
    series: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  http.route(SESSIONS_PATH, sessions)
  // Every session the panel may open answers its view, since an unrouted view has no `seq`.
  for (const s of sessions) http.route(viewPath(s.id), view(s), 200)
}

const renderShell = (path: string) =>
  renderApp(
    <Routes>
      <Route element={<AppShell />}>
        <Route
          path="projects/:projectId/*"
          element={
            <>
              <UrlSync />
              <WorkspaceFrame assistant={<AssistantColumn projectId={ALPHA} />}>
                <Stage empty={null} />
              </WorkspaceFrame>
            </>
          }
        />
        <Route path="projects" element={<div>projects page</div>} />
      </Route>
    </Routes>,
    { route: path, stub: http },
  )

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

const reportRoutes = () => {
  const docs = `/api/v1/projects/${ALPHA}/documents/r1`
  http.route(
    docs,
    reportDoc({ name: "Overview", project_id: ALPHA, markdown: "## Section One\n\nBody." }),
  )
  http.route(`${docs}/versions`, [])
  http.route(`/api/v1/projects/${ALPHA}/documents`, [])
  http.route(`/api/v1/projects/${ALPHA}/contents`, {
    reports: [
      {
        id: "r1",
        name: "Overview",
        slug: "overview",
        created_at: "2025-01-01T00:00:00Z",
        updated_at: "2025-01-01T00:00:00Z",
        network_paths: [NETWORK_ENTRY.path],
      },
    ],
    runs: [],
    sessions: [],
    other_session_count: 0,
  })
}
const openReport = () =>
  useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: ALPHA })
const inspectorButton = () => screen.findByRole("button", { name: "Inspector" })
const sheet = () => screen.queryByRole("dialog", { name: "Inspector" })
const openSheet = async () => {
  await userEvent.click(await inspectorButton())
  return within(await screen.findByRole("dialog", { name: "Inspector" }))
}
const sheetGone = () => waitFor(() => expect(sheet()).not.toBeInTheDocument())

const openSidebar = () => screen.queryByRole("button", { name: "Open sidebar" })
const bar = () => within(screen.getByRole("banner"))
const places = () => screen.queryByRole("group", { name: "Show" })
const chatItem = () => screen.findByRole("button", { name: "Chat" })
const tabsItem = () => screen.getByRole("button", { name: /^Tabs, \d+ open$/ })
const composer = () => screen.getByRole("textbox")
const tabStrip = () => screen.findAllByRole("tablist")
const selectedTab = () => within(editorTabStrip()).getByRole("tab", { selected: true }).textContent
const openTab = (path = "n1") =>
  useLayoutStore.getState().open({ kind: "network", path, projectId: ALPHA })
const closeTab = (id: string) => useLayoutStore.getState().close({ kind: "network", id })
const ONE = { sessions: [session("s1", "Grid capacity")] }

describe("on desktop", () => {
  it("shows the column beside the stage, with no phone bar", async () => {
    useLayoutStore.getState().setActiveProject(ALPHA)
    openTab()
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)

    expect(await screen.findByRole("button", { name: "History" })).toBeVisible()
    expect(await screen.findAllByRole("tablist")).not.toHaveLength(0)
    expect(places()).not.toBeInTheDocument()
    expect(openSidebar()).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Close tab" })).not.toBeInTheDocument()
  })
})

describe("on a phone, outside a project", () => {
  beforeEach(() => {
    mobile.value = true
    window.innerWidth = 390
  })

  it("carries the five rail entries in the bar, with no menu or switch", async () => {
    routes()
    renderShell("/projects")

    await screen.findByText("projects page")
    await bar().findByRole("button", { name: "Account" })
    const rail = within(bar().getByRole("navigation", { name: "Rail" }))
    for (const name of ["Start", "Projects"]) expect(rail.getByRole("link", { name })).toBeVisible()
    expect(rail.getByRole("button", { name: "Search and commands" })).toBeVisible()
    expect(rail.getByRole("link", { name: "Settings" })).toBeVisible()
    expect(rail.queryByRole("button", { name: "Chats" })).not.toBeInTheDocument()
    expect(openSidebar()).not.toBeInTheDocument()
    expect(places()).not.toBeInTheDocument()
  })
})

describe("on a phone, in a project", () => {
  beforeEach(() => {
    mobile.value = true
    window.innerWidth = 390
    useLayoutStore.getState().setActiveProject(ALPHA)
  })

  it("holds the menu, the title and the switch, and no rail", async () => {
    openTab()
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)

    expect(await bar().findByText("Alpha")).toBeVisible()
    expect(openSidebar()).toHaveAttribute("aria-expanded", "false")
    expect(places()).toBeVisible()
    expect(tabsItem()).toHaveAttribute("aria-pressed", "true")
    expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()
  })

  it("shows one place at a time, keeping the draft and the active tab", async () => {
    openTab("n1")
    openTab("n2")
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()
    const active = selectedTab()

    await userEvent.click(await chatItem())
    await userEvent.type(composer(), "half-typed")
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument()

    await userEvent.click(tabsItem())
    expect(selectedTab()).toBe(active)
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()

    await userEvent.click(await chatItem())
    expect(composer()).toHaveValue("half-typed")
  })

  it("stays put when the active place is pressed again", async () => {
    openTab()
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()

    await userEvent.click(tabsItem())

    expect(tabsItem()).toHaveAttribute("aria-pressed", "true")
    expect(editorTabStrip()).toBeVisible()
  })

  it("counts the open tabs as they open and close", async () => {
    openTab("n1")
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()
    expect(tabsItem()).toHaveAccessibleName("Tabs, 1 open")
    expect(tabsItem()).toHaveTextContent("1")

    act(() => openTab("n2"))
    expect(tabsItem()).toHaveAccessibleName("Tabs, 2 open")

    act(() => closeTab("n1"))
    act(() => closeTab("n2"))
    expect(tabsItem()).toHaveAccessibleName("Tabs, 0 open")
    expect(tabsItem()).toBeEnabled()
  })

  it("brings the tabs forward when one opens from the chat", async () => {
    openTab("n1")
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await userEvent.click(await chatItem())

    act(() => openTab("n2"))

    expect(tabsItem()).toHaveAttribute("aria-pressed", "true")
    expect(await tabStrip()).not.toHaveLength(0)
  })

  it("keeps the switch in a fresh project, with Tabs disabled", async () => {
    useLayoutStore.setState({ chatOnly: true })
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)

    expect(await chatItem()).toHaveAttribute("aria-pressed", "true")
    expect(tabsItem()).toBeDisabled()
  })

  it("names the chat on the chat and the project on the tabs", async () => {
    openTab()
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    expect(await bar().findByText("Alpha")).toBeVisible()
    expect(bar().queryByText("Grid capacity")).not.toBeInTheDocument()

    await userEvent.click(await chatItem())

    expect(await bar().findByRole("button", { name: "Grid capacity" })).toBeVisible()
    expect(bar().queryByText("Alpha")).not.toBeInTheDocument()
  })

  it("leaves the chat card without a header row, still announcing the status", async () => {
    openTab()
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await userEvent.click(await chatItem())
    await bar().findByRole("button", { name: "Grid capacity" })

    expect(screen.queryByRole("button", { name: "History" })).not.toBeInTheDocument()
    expect(screen.getAllByRole("button", { name: "Grid capacity" })).toHaveLength(1)
    expect(screen.getByTestId("assistant-status")).toBeInTheDocument()
  })

  it("renames the chat from the bar", async () => {
    openTab()
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await userEvent.click(await chatItem())

    await userEvent.click(await bar().findByRole("button", { name: "Grid capacity" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await bar().findByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed{Enter}")

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "PATCH")?.body).toEqual({ name: "Renamed" }),
    )
  })

  it("opens the drawer from the menu and gets focus back", async () => {
    openTab()
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()
    const menu = openSidebar()!
    expect(menu).toHaveAttribute("aria-haspopup", "dialog")

    await userEvent.click(menu)
    expect(await screen.findByRole("dialog", { name: "Sidebar" })).toBeVisible()
    expect(menu).toHaveAttribute("aria-expanded", "true")

    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())
    expect(menu).toHaveFocus()
    expect(menu).toHaveAttribute("aria-expanded", "false")
  })

  it("shows a two-group layout in one group and splits it again when widened", async () => {
    openTab("n1")
    openTab("n2")
    const store = useLayoutStore.getState()
    const [group] = store.projects[ALPHA].history.present.groups
    store.newGroup({ kind: "network", id: "n2" }, "right", group.id)
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    const regions = () => screen.getAllByRole("region", { name: /^Tab group/ })

    await tabStrip()
    expect(regions()).toHaveLength(1)
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(2)

    mobile.value = false
    window.innerWidth = 1440
    fireEvent(window, new Event("resize"))
    await waitFor(() => expect(regions()).toHaveLength(2))
  })

  it("closes the active chip and shows the next", async () => {
    openTab("n1")
    openTab("n2")
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()
    const close = () => within(editorTabStrip()).getByRole("button", { name: "Close tab" })
    expect(within(editorTabStrip()).getByRole("tab", { selected: true })).toContainElement(close())

    await userEvent.click(close())

    expect(tabsItem()).toHaveAccessibleName("Tabs, 1 open")
    expect(within(editorTabStrip()).getByRole("tab", { selected: true })).toContainElement(close())
  })

  it("offers no move to a new group on a chip", async () => {
    openTab("n1")
    openTab("n2")
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()

    fireEvent.contextMenu(within(editorTabStrip()).getByRole("tab", { selected: true }))

    expect(await screen.findByRole("menuitem", { name: "Close others" })).toBeVisible()
    expect(screen.queryByRole("menuitem", { name: /Move to new group/ })).not.toBeInTheDocument()
  })

  it("leaves the layout undo shortcut off", async () => {
    openTab("n1")
    openTab("n2")
    routes(ONE)
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()

    await userEvent.keyboard("{Control>}z{/Control}")

    expect(tabsItem()).toHaveAccessibleName("Tabs, 2 open")
  })

  it("closes the session stream while hidden and reopens it on reveal, the reply still on screen", async () => {
    ScriptedEventSource.script = [
      { event: "text-delta", message_id: "m-live", delta: "Replayed answer." },
    ]
    routes({ sessions: [session("s1", "Grid capacity")] })
    http.route(
      viewPath("s1"),
      view(session("s1", "Grid capacity"), {
        messages: [
          {
            id: "m-live",
            role: "assistant",
            parts: { version: 1, parts: [] },
            parts_seq: "0",
            active: true,
            status: "streaming",
            created_at: "2025-01-01T00:00:00Z",
          },
        ],
      }),
      200,
    )
    renderShell(`/projects/${ALPHA}`)
    await userEvent.click(await chatItem())

    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
    expect(await screen.findByText(/Replayed answer\./)).toBeInTheDocument()
    expect(ScriptedEventSource.instances[0].url).toContain("/api/v1/agent/sessions/s1/stream")

    await userEvent.click(tabsItem())
    await waitFor(() => expect(ScriptedEventSource.instances.every((i) => i.closed)).toBe(true))

    await userEvent.click(await chatItem())
    await waitFor(() => expect(ScriptedEventSource.instances.at(-1)!.closed).toBe(false))
    expect(ScriptedEventSource.instances.at(-1)!.closed).toBe(false)
    // The reopen replays the delta under a fresh log id.
    expect(await screen.findByText(/Replayed answer\./)).toBeVisible()
  })
})

describe("the inspector on a phone", () => {
  beforeEach(() => {
    mobile.value = true
    window.innerWidth = 390
    useLayoutStore.getState().setActiveProject(ALPHA)
    routes(ONE)
    reportRoutes()
  })

  it("opens as a sheet listing the report's sections", async () => {
    openReport()
    renderShell(`/projects/${ALPHA}`)
    const button = await inspectorButton()
    expect(button).toHaveAttribute("aria-haspopup", "dialog")
    expect(button).toHaveAttribute("aria-expanded", "false")

    const inside = await openSheet()

    for (const name of ["Outline", "Properties", "Linked", "History"])
      expect(inside.getByRole("heading", { name })).toBeVisible()
    expect(button).toHaveAttribute("aria-expanded", "true")
  })

  it.each(["Close button", "Escape"])("closes on %s and returns focus", async (way) => {
    openReport()
    renderShell(`/projects/${ALPHA}`)
    const button = await inspectorButton()
    const inside = await openSheet()

    if (way === "Escape") await userEvent.keyboard("{Escape}")
    else await userEvent.click(inside.getByRole("button", { name: "Close" }))

    await sheetGone()
    expect(button).toHaveFocus()
  })

  it("stays closed for a tab with the desktop flag set", async () => {
    openReport()
    useLayoutStore.getState().setInspector({ kind: "report", id: "r1" }, true)
    renderShell(`/projects/${ALPHA}`)

    expect(await inspectorButton()).toHaveAttribute("aria-expanded", "false")
    expect(sheet()).not.toBeInTheDocument()
  })

  it("closes on an outline jump", async () => {
    openReport()
    renderShell(`/projects/${ALPHA}`)
    const inside = await openSheet()

    await userEvent.click(await inside.findByRole("button", { name: "Section One" }))

    await sheetGone()
  })

  it("closes when a linked network opens", async () => {
    openReport()
    renderShell(`/projects/${ALPHA}`)
    const inside = await openSheet()

    await userEvent.click(
      await inside.findByRole("button", { name: NETWORK_ENTRY.path.split("/").pop() }),
    )

    await sheetGone()
    expect(tabsItem()).toHaveAccessibleName("Tabs, 2 open")
  })

  it("does not come back after the active tab changes and returns", async () => {
    openTab("n1")
    openReport()
    renderShell(`/projects/${ALPHA}`)
    await openSheet()

    act(() => useLayoutStore.getState().activate({ kind: "network", id: "n1" }))
    await sheetGone()
    act(() => useLayoutStore.getState().activate({ kind: "report", id: "r1" }))

    expect(await inspectorButton()).toHaveAttribute("aria-expanded", "false")
    expect(sheet()).not.toBeInTheDocument()
  })

  it("closes when the chat comes forward", async () => {
    openReport()
    renderShell(`/projects/${ALPHA}`)
    await openSheet()

    act(() => useLayoutStore.getState().setMobileView("chat"))

    await sheetGone()
    await userEvent.click(tabsItem())
    expect(await inspectorButton()).toHaveAttribute("aria-expanded", "false")
    expect(sheet()).not.toBeInTheDocument()
  })

  it("has no button for a kind without sections", async () => {
    openTab()
    renderShell(`/projects/${ALPHA}`)
    await tabStrip()

    expect(screen.queryByRole("button", { name: "Inspector" })).not.toBeInTheDocument()
  })
})
