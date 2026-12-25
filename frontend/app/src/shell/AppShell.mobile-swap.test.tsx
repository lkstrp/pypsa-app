/**
 * The assistant column is always beside the stage on desktop, with no toggle. Below md the shell header
 * carries the one toggle that swaps stage and assistant, and the hidden side keeps its state.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { AssistantColumn, useActiveSessions } from "@/features/assistant"
import { DEFAULT_FRAME, Stage, UrlSync, WorkspaceFrame, useLayoutStore } from "@/workspace"
import {
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  LIST_META,
  NETWORK_ENTRY,
  VERSION,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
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
  useLayoutStore.setState({ projects: {}, activeProjectId: null, frame: { ...DEFAULT_FRAME } })
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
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
  // A network tab opens on Results: an empty board for it to read.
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
        <Route path="networks" element={<div>networks page</div>} />
      </Route>
    </Routes>,
    { route: path, stub: http },
  )

const toggle = () => screen.queryByRole("button", { name: /^show (assistant|stage)$/i })
const columnHeader = () => screen.findByRole("button", { name: "History" })
const openTab = () =>
  useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: ALPHA })
const closeTab = () => useLayoutStore.getState().close({ kind: "network", id: "n1" })

describe("on desktop", () => {
  beforeEach(() => {
    useLayoutStore.getState().setActiveProject(ALPHA)
  })

  it("shows the column beside an empty stage, with no chat toggle", async () => {
    routes({ sessions: [session("s1", "Grid capacity")] })
    renderShell(`/projects/${ALPHA}`)

    expect(await columnHeader()).toBeVisible()
    expect(screen.queryByRole("button", { name: /(hide|show) chat/i })).not.toBeInTheDocument()
    expect(toggle()).not.toBeInTheDocument()
  })

  it("keeps the column, with no toggle, while tabs are open and after they close", async () => {
    openTab()
    routes({ sessions: [session("s1", "Grid capacity")] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findAllByRole("tablist")
    expect(await columnHeader()).toBeVisible()
    expect(screen.queryByRole("button", { name: /(hide|show) chat/i })).not.toBeInTheDocument()
    expect(toggle()).not.toBeInTheDocument()

    act(() => closeTab())
    expect(await columnHeader()).toBeVisible()
  })

  it("shows the unconfigured placeholder in the column, with no toggle", async () => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
    routes({ agent: "unconfigured" })
    renderShell(`/projects/${ALPHA}`)

    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument()
    expect(toggle()).not.toBeInTheDocument()
  })

  it("has no toggle on non-workspace routes", async () => {
    // No UrlSync mounts on /networks, so no project is active there.
    useLayoutStore.getState().setActiveProject(null)
    routes()
    renderShell("/networks")

    await screen.findByText("networks page")
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/version/")).toBe(true))
    expect(toggle()).not.toBeInTheDocument()
  })
})

describe("on mobile", () => {
  beforeEach(() => {
    mobile.value = true
    useLayoutStore.getState().setActiveProject(ALPHA)
    openTab()
  })

  it("swaps stage and assistant through the header toggle", async () => {
    routes({ sessions: [session("s1", "Grid capacity")] })
    renderShell(`/projects/${ALPHA}`)

    await screen.findAllByRole("tablist")
    const show = await screen.findByRole("button", { name: "Show assistant" })
    expect(show).toHaveAttribute("aria-pressed", "false")

    await userEvent.click(show)
    expect(await columnHeader()).toBeVisible()
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Show stage" }))
    expect(await screen.findAllByRole("tablist")).not.toHaveLength(0)
    expect(screen.getByRole("button", { name: "History", hidden: true })).not.toBeVisible()
  })

  it("brings the stage forward when a tab opens while the assistant is showing", async () => {
    routes({ sessions: [session("s1", "Grid capacity")] })
    renderShell(`/projects/${ALPHA}`)
    await userEvent.click(await screen.findByRole("button", { name: "Show assistant" }))
    expect(await columnHeader()).toBeVisible()

    act(() => useLayoutStore.getState().open({ kind: "network", path: "n2", projectId: ALPHA }))

    expect(await screen.findByRole("button", { name: "Show assistant" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "History", hidden: true })).not.toBeVisible()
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
    await userEvent.click(await screen.findByRole("button", { name: "Show assistant" }))

    await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
    expect(await screen.findByText(/Replayed answer\./)).toBeInTheDocument()
    expect(ScriptedEventSource.instances[0].url).toContain("/api/v1/agent/sessions/s1/stream")

    await userEvent.click(await screen.findByRole("button", { name: "Show stage" }))
    await waitFor(() => expect(ScriptedEventSource.instances.every((i) => i.closed)).toBe(true))

    await userEvent.click(await screen.findByRole("button", { name: "Show assistant" }))
    await waitFor(() => expect(ScriptedEventSource.instances.at(-1)!.closed).toBe(false))
    expect(ScriptedEventSource.instances.at(-1)!.closed).toBe(false)
    // The reopen replays the delta under a fresh log id; the text stays on screen either way.
    expect(await screen.findByText(/Replayed answer\./)).toBeVisible()
  })
})
