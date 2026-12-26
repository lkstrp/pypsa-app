/**
 * The assistant inside a project workspace. What is pinned here is the scoping
 * and the memory. The panel only ever asks for its own project's sessions, a
 * session it starts is filed under that project, and each project remembers the
 * session it was last on.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import { AppDialogs } from "@/shell"
import { useDialogStore } from "@/lib/stores/dialogs"
import {
  DEFAULT_FRAME,
  focusedRef,
  refOf,
  show,
  tabKey,
  useLayoutStore,
  useUnseen,
} from "@/workspace"
import { resetAttention } from "@/workspace/attention"
import { refKey } from "@/workspace/layout/model"
import { seedTabs, stageKeys } from "@/workspace/layout/test-support"
import { requestChatMessage, requestNewChat, useActiveSessions } from "./sessions"
import {
  LIST_META,
  RUN,
  VERSION,
  apiRequests,
  renderApp,
  stubFetch,
  testQueryClient,
  toasts,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { components } from "@/lib/api/schema"
import type { WireFrame } from "@/lib/api/types"
import { ShortcutHost } from "@/lib/shortcuts/dispatch"
import { RegionSelector } from "@/features/feedback/RegionSelector"
import { agentKeys, authKeys, projectFilterQ, seedSessionView } from "@/lib/api/queries"
import AssistantColumn from "./AssistantColumn"
import {
  askMessage,
  assistantMessage,
  holdBack,
  textCard,
  toolCall,
  userMessage,
} from "./chat-pane.test.fixtures"
import { clearChatDraft, newChatDraftKey, peekChatDraft, sessionDraftKey } from "./drafts"

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const BETA = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
const ME = "u1"

const SESSIONS_PATH = "/api/v1/agent/sessions/"
const S1_MESSAGES = "/api/v1/agent/sessions/s1/messages"
const S9_MESSAGES = "/api/v1/agent/sessions/s9/messages"

const project = (
  id: string,
  name: string,
  effective_role: "owner" | "editor" | "viewer" = "owner",
) => ({
  id,
  name,
  description: null,
  effective_role,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
})

const session = (id: string, name: string, project_id: string = ALPHA) => ({
  id,
  name,
  node_models: {},
  agent_models: [],
  project_id,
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
  vi.clearAllMocks()
  useActiveSessions.setState({ activeSessions: {}, pendingMessage: {} })
  useLayoutStore.setState({
    projects: {},
    activeProjectId: null,
    frame: { ...DEFAULT_FRAME },
  })
  useDialogStore.setState({ open: null })
  resetAttention()
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
  // The draft stash outlives the panel, so tests sharing a session must not inherit text.
  for (const key of [sessionDraftKey("s1"), sessionDraftKey("s9"), newChatDraftKey(ALPHA)])
    clearChatDraft(key)
})

interface SetupOptions {
  agent?: "unconfigured" | "ready"
  modelManagement?: "admin_page" | "settings_page" | null
  pixiAvailable?: boolean
  sessions?: ReturnType<typeof session>[]
}

const routes = ({
  agent = "ready",
  modelManagement = null,
  pixiAvailable = true,
  sessions = [],
}: SetupOptions = {}) => {
  http.route("/api/v1/version/", {
    ...VERSION,
    agent,
    model_management: modelManagement,
    pixi_available: pixiAvailable,
  })
  http.route("/api/v1/auth/me", {
    id: ME,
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
  http.route(`/api/v1/projects/${BETA}`, project(BETA, "Beta"))
  http.route(`/api/v1/projects/${BETA}/contents`, {
    reports: [],
    runs: [],
    sessions: [],
    other_session_count: 0,
  })
  http.route(`/api/v1/projects/${BETA}/networks`, { data: [] })
  http.route("/api/v1/runs/run-1", { ...RUN, id: "run-1", status: "RUNNING" })
  http.route(S9_MESSAGES, { message_id: "m9" })
  http.route(SESSIONS_PATH, sessions)
  // Every session the panel may open answers its view; the listed ones override the defaults.
  for (const s of [
    session("s1", "Grid capacity"),
    session("s2", "Cost curve"),
    session("s9", "New session"),
    ...sessions,
  ]) {
    http.route(viewPath(s.id), view(s), 200)
  }
}

function PathProbe() {
  return <div data-testid="path">{useLocation().pathname}</div>
}

const renderUi = (ui: React.ReactNode, path = "/") =>
  renderApp(
    <>
      {ui}
      <AppDialogs />
    </>,
    { route: path, stub: http },
  )

/** The filter the last session list request carried, parsed. */
const lastSessionFilter = () => {
  const url = http.requests
    .filter((r) => r.method === "GET" && r.path === SESSIONS_PATH)
    .at(-1)!.url
  const raw = new URL(url).searchParams.get("filter_q")
  return raw ? JSON.parse(raw) : null
}

const projectFacet = (value: string) => ({
  type: "in",
  field: "project",
  values: [value],
})

const TWO = [session("s1", "Grid capacity", ALPHA), session("s2", "Cost curve", ALPHA)]

const postsTo = (path: string) =>
  http.requests.filter((r) => r.method === "POST" && r.path === path)
const s1Posts = () => postsTo(S1_MESSAGES)
const errorToasts = () => toasts().filter((t) => t.kind === "error")

/** The header's History button. */
const historyTrigger = () => screen.getByRole("button", { name: "History" })

/** Open the chat-history popover from the header. */
const openHistory = async () => userEvent.click(historyTrigger())

const historyList = () => screen.queryByRole("listbox", { name: "Chats" })

/**
 * Waits until the history popover marks `name` as the open session (null: none
 * is open). Opens the popover to read it, and closes it again if it was closed.
 */
const expectActive = (name: string | null) =>
  waitFor(async () => {
    const wasOpen = historyList() !== null
    if (!wasOpen) await openHistory()
    try {
      const list = await screen.findByRole("listbox", { name: "Chats" })
      const selected = list.querySelector('[aria-selected="true"]')
      expect(selected?.textContent ?? null).toBe(name)
    } finally {
      if (!wasOpen) {
        await userEvent.keyboard("{Escape}")
        await waitFor(() => expect(historyList()).toBeNull())
      }
    }
  })

/** The history popover's own row, apart from the header button of the same name. */
const popoverNewConversation = () =>
  screen
    .queryAllByRole("button", { name: "New conversation" })
    .filter((b) => !screen.getByTestId("assistant-header").contains(b))

/** Start a new conversation through the history popover's first row. */
const startNewConversation = async () => {
  await openHistory()
  await waitFor(() => expect(popoverNewConversation()).toHaveLength(1))
  await userEvent.click(popoverNewConversation()[0])
}

/** Open a history row's own overflow menu (Rename/Delete for that row). */
const openRowMenu = async (name: string) =>
  userEvent.click(await screen.findByRole("button", { name: `Actions for ${name}` }))

describe("AssistantColumn", () => {
  it("has no stage-arranging toggle in the header", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await screen.findByTestId("assistant-header")
    expect(
      screen.queryByRole("button", {
        name: "Let the assistant arrange the stage",
      }),
    ).not.toBeInTheDocument()
  })

  it("throws a failing session view to the boundary with the server's detail, and retry refetches it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), { detail: "Session store is down" }, 500)
    renderUi(<AssistantColumn projectId={ALPHA} />)
    expect(await screen.findByText("Session store is down")).toBeInTheDocument()

    http.route(viewPath("s1"), view(session("s1", "Grid capacity", ALPHA)), 200)
    await userEvent.click(screen.getByRole("button", { name: /^retry$/i }))
    expect(await screen.findByPlaceholderText(/ask/i)).toBeInTheDocument()
  })

  it("answers a session 404 inside the panel and leaves the workspace boundary alone", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), { detail: "Not found" }, 404)
    const onNotFound = vi.fn()
    renderApp(
      <QueryBoundary onNotFound={onNotFound}>
        <AssistantColumn projectId={ALPHA} />
      </QueryBoundary>,
      { stub: http },
    )
    expect(await screen.findByText("This chat is no longer available")).toBeInTheDocument()
    expect(onNotFound).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole("button", { name: "Start chat" }))
    await expectActive(null)
    expect(screen.queryByText("This chat is no longer available")).not.toBeInTheDocument()
  })

  it("asks only for the project's own sessions and lists them", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await expectActive("Grid capacity")
    await waitFor(() => expect(lastSessionFilter()).toEqual(projectFacet(ALPHA)))
  })

  it("does not centre the header in chat-only", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    const header = await screen.findByTestId("assistant-header")
    act(() => useLayoutStore.getState().setChatOnly(true))
    expect(header).not.toHaveClass("mx-auto")
    act(() => useLayoutStore.getState().setChatOnly(false))
  })

  it("renders no header and no History button without a project", async () => {
    routes()
    renderUi(<AssistantColumn />)
    await screen.findByRole("textbox")
    expect(screen.queryByTestId("assistant-header")).toBeNull()
    expect(screen.queryByRole("button", { name: "History" })).toBeNull()
  })

  it("reuses the project a failed first send created when sending again", async () => {
    routes()
    const list = {
      data: [project(ALPHA, "Alpha")],
      meta: { ...LIST_META, total: 1, count: 1 },
    }
    http.route("/api/v1/projects/", (r: RecordedRequest) =>
      r.method === "POST" ? project(ALPHA, "Alpha") : list,
    )
    http.route(SESSIONS_PATH, { detail: "Session store is down" }, 500)
    renderUi(<AssistantColumn />)

    await userEvent.type(await screen.findByRole("textbox"), "First{Enter}")
    await waitFor(() => expect(postsTo(SESSIONS_PATH)).toHaveLength(1))
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled())
    await userEvent.type(screen.getByRole("textbox"), "{Enter}")
    await waitFor(() => expect(postsTo(SESSIONS_PATH)).toHaveLength(2))

    expect(postsTo("/api/v1/projects/")).toHaveLength(1)
  })

  it("shows the new-chat composer, not an eager session, when the project has none", async () => {
    routes({ sessions: [] })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    await expectActive(null)
  })

  it("creates the session on the first message send, then opens it", async () => {
    routes({ sessions: [] })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    const box = await screen.findByPlaceholderText(/ask/i)
    http.reply(session("s9", "New session", ALPHA))
    // The refetch after the create carries the new session.
    http.route(SESSIONS_PATH, [session("s9", "New session", ALPHA)])
    await userEvent.type(box, "Hello there")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "POST" && r.path === SESSIONS_PATH)?.body,
      ).toEqual({ project_id: ALPHA }),
    )
    // The create landed, so the created session opens in the cache the composer wrote.
    await expectActive("New session")
  })

  it("creates the session on the first message, posts it there and shows it", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await startNewConversation()
    const box = await screen.findByPlaceholderText(/ask/i)
    http.reply(session("s9", "New session", ALPHA))
    // The refetch after the create carries the new session.
    http.route(SESSIONS_PATH, [session("s9", "New session", ALPHA), ...TWO])
    await userEvent.type(box, "Into the new one")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await expectActive("New session")
    await waitFor(() =>
      expect(
        http.requests.find(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
        )?.body,
      ).toEqual({
        content: "Into the new one",
        context: { focused: null, stage: null },
      }),
    )
    expect(
      http.requests.some(
        (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/messages",
      ),
    ).toBe(false)
  })

  it("swaps to the new-chat composer when New conversation is picked with a session open", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await startNewConversation()

    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    await expectActive(null)
  })

  it("remembers a session per project rather than one for all of them, across a remount", async () => {
    routes({ sessions: TWO })
    useActiveSessions.setState({ activeSessions: { [ALPHA]: "s2" } })
    const alpha = renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Cost curve")
    alpha.unmount()

    const beta = renderUi(<AssistantColumn projectId={BETA} />)
    await expectActive("Grid capacity")
    beta.unmount()

    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Cost curve")
  })

  it("keeps a session's unsent draft across picking another session and back", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Unsent thought")

    await openHistory()
    await userEvent.click(await screen.findByText("Cost curve"))
    await expectActive("Cost curve")
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")

    await openHistory()
    await userEvent.click(await screen.findByText("Grid capacity"))
    await expectActive("Grid capacity")
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Unsent thought")
  })

  it("shows a skeleton, not the composer, while a remembered session's list loads", async () => {
    useActiveSessions.setState({ activeSessions: { [ALPHA]: "s2" } })
    routes({ sessions: TWO })
    holdBack(SESSIONS_PATH, 300)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByTestId("panel-loading")).toBeInTheDocument()
    expect(screen.queryByText("What should we look at?")).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/ask/i)).not.toBeInTheDocument()

    await expectActive("Cost curve")
    expect(await screen.findByPlaceholderText(/ask/i)).toBeInTheDocument()
    expect(screen.queryByTestId("panel-loading")).not.toBeInTheDocument()
  })

  it("falls back to the first session when the remembered one is gone", async () => {
    useActiveSessions.setState({
      activeSessions: { [ALPHA]: "deleted-elsewhere" },
    })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("deleted-elsewhere"), { detail: "Not found" }, 404)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await expectActive("Grid capacity")
    expect(apiRequests(http).some((r) => r.path === viewPath("deleted-elsewhere"))).toBe(false)
  })

  it("says watching the run for a session with a run monitor in flight", async () => {
    // The header reads monitors off the open session's stream-patched view, never the list item,
    // so the status tracks a monitor arming or settling mid-turn though the list is never reinvalidated.
    const waiting = view(session("s1", "Grid capacity", ALPHA), {
      monitors: [
        {
          id: "mon-1",
          kind: "run",
          subject_id: "run-1",
          name: "cfg.yaml",
          state: "armed",
          started_at: "2025-01-01T00:00:00Z",
          run_status: "RUNNING",
        },
      ],
    })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), waiting, 200)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await waitFor(() =>
      expect(screen.getByTestId("assistant-status")).toHaveTextContent("watching the run"),
    )
  })

  it("drops watching the run once the run has finished, though its monitor is still armed", async () => {
    const waiting = view(session("s1", "Grid capacity", ALPHA), {
      monitors: [
        {
          id: "mon-1",
          kind: "run",
          subject_id: "run-1",
          name: "cfg.yaml",
          state: "armed",
          started_at: "2025-01-01T00:00:00Z",
          run_status: "RUNNING",
        },
      ],
    })
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(viewPath("s1"), waiting, 200)
    http.route("/api/v1/runs/run-1", { ...RUN, id: "run-1", status: "COMPLETED" }, 200)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await waitFor(() =>
      expect(apiRequests(http).some((r) => r.path === "/api/v1/runs/run-1")).toBe(true),
    )
    await waitFor(() => expect(screen.getByTestId("assistant-status")).toHaveTextContent("ready"))
  })

  it("a row's Actions menu renames that row's session without changing the active one", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await openHistory()
    await openRowMenu("Cost curve")
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await screen.findByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed row{Enter}")

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "PATCH" && r.path === "/api/v1/agent/sessions/s2")
          ?.body,
      ).toEqual({ name: "Renamed row" }),
    )
    await expectActive("Grid capacity")
  })

  it("a row's Actions menu offers Delete, opening the shared confirm for that row", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await openHistory()
    await openRowMenu("Cost curve")
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    expect(await screen.findByText("Delete chat?")).toBeInTheDocument()
    expect(screen.getByText(/Cost curve/)).toBeInTheDocument()
    expect(screen.queryByRole("listbox", { name: "Chats" })).not.toBeInTheDocument()
  })

  it("hides New conversation and row actions for a viewer, who can still open and pick from history", async () => {
    routes({ sessions: TWO })
    http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha", "viewer"))
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await expectActive("Grid capacity")

    await openHistory()
    await screen.findByRole("listbox", { name: "Chats" })
    expect(popoverNewConversation()).toHaveLength(0)
    expect(screen.queryByRole("button", { name: /^Actions for/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("option", { name: /Cost curve/ }))
    await expectActive("Cost curve")
  })

  it("opens the empty new-chat composer when requestNewChat targets this project", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    act(() => requestNewChat(ALPHA))

    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    await expectActive(null)
  })

  it("sends a requested chat message through the active session and clears it", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route("/api/v1/agent/sessions/s1/messages", { message_id: "m1" })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() =>
      expect(
        http.requests.filter(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/messages",
        ),
      ).toHaveLength(1),
    )
    const sent = http.requests.find((r) => r.path === "/api/v1/agent/sessions/s1/messages")!
    expect(sent.body).toMatchObject({ content: "Adjust this chart" })
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("keeps a requested message when sending it to the active session fails", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { detail: "boom" }, 500)
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() =>
      expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Adjust this chart"),
    )
    expect(peekChatDraft(sessionDraftKey("s1"))).toBe("Adjust this chart")
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("puts a rejected requested message in front of the text already typed", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { detail: "boom" }, 500)
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "My own words")

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    const joined = "Adjust this chart\n\nMy own words"
    await waitFor(() => expect(screen.getByPlaceholderText(/ask/i)).toHaveValue(joined))
    expect(peekChatDraft(sessionDraftKey("s1"))).toBe(joined)
  })

  it("holds a requested message while a send is in flight, then sends it once", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { message_id: "m1" })
    holdBack(S1_MESSAGES, 200, "POST")
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Typed first")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    expect(screen.getByPlaceholderText(/ask/i)).toBeDisabled()

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBe("Adjust this chart")

    await waitFor(() => expect(s1Posts()).toHaveLength(2))
    expect(s1Posts().map((r) => (r.body as { content: string }).content)).toEqual([
      "Typed first",
      "Adjust this chart",
    ])
    await new Promise((resolve) => setTimeout(resolve, 300))
    expect(s1Posts()).toHaveLength(2)
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("creates a session, then sends, when the project has no chat", async () => {
    routes({ sessions: [] })
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) => (r.method === "POST" ? session("s9", "New session") : []),
      200,
    )
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await screen.findByText("What should we look at?")

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() =>
      expect(
        http.requests.some(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
        ),
      ).toBe(true),
    )
    expect(useActiveSessions.getState().activeSessions[ALPHA]).toBe("s9")
  })

  it("keeps a requested message when sending it to a freshly created session fails", async () => {
    routes({ sessions: [] })
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) => (r.method === "POST" ? session("s9", "New session") : []),
      200,
    )
    http.route(S9_MESSAGES, { detail: "boom" }, 500)
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await screen.findByText("What should we look at?")
    // The refetch after the create carries the new session.
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) =>
        r.method === "POST" ? session("s9", "New session") : [session("s9", "New session")],
      200,
    )

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() => expect(useActiveSessions.getState().activeSessions[ALPHA]).toBe("s9"))
    expect(peekChatDraft(sessionDraftKey("s9"))).toBe("Adjust this chart")
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Adjust this chart")
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBeUndefined()
  })

  it("holds a requested message while the session list loads, then sends it once", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    http.route(S1_MESSAGES, { message_id: "m1" })
    holdBack(SESSIONS_PATH, 300)
    act(() => requestChatMessage(ALPHA, "Adjust this chart"))
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByTestId("panel-loading")).toBeInTheDocument()
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBe("Adjust this chart")

    await waitFor(() => expect(s1Posts()).toHaveLength(1))
    expect(s1Posts()[0]!.body).toMatchObject({ content: "Adjust this chart" })
    await new Promise((resolve) => setTimeout(resolve, 200))
    expect(s1Posts()).toHaveLength(1)
    expect(postsTo(SESSIONS_PATH)).toHaveLength(0)
  })

  it("leaves the typed new-chat draft alone and sends a requested message with defaults", async () => {
    routes({ sessions: [] })
    http.route(
      SESSIONS_PATH,
      (r: { method: string }) => (r.method === "POST" ? session("s9", "New session") : []),
      200,
    )
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Half a thought")

    act(() => requestChatMessage(ALPHA, "Adjust this chart"))

    await waitFor(() => expect(postsTo(S9_MESSAGES)).toHaveLength(1))
    expect(postsTo(SESSIONS_PATH).map((r) => r.body)).toEqual([{ project_id: ALPHA }])
    expect(peekChatDraft(newChatDraftKey(ALPHA))).toBe("Half a thought")
  })

  describe("a chart-ref frame", () => {
    const NET = { kind: "network", projectId: ALPHA, path: "n1" } as const
    const REPORT = {
      kind: "report",
      projectId: ALPHA,
      reportId: "r1",
    } as const
    const chartRef = (): WireFrame => ({
      event: "part",
      message_id: "m1",
      index: 0,
      part: {
        type: "chart-ref",
        project_id: ALPHA,
        address: { surface: "network:n1", section: "results", item: "e1" },
        title: "Chart",
      },
    })
    const Flags = () => <p data-testid="flags">{useUnseen(tabKey(NET)).join(",")}</p>

    async function openWithActiveReport() {
      routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
      seedTabs([REPORT])
      renderUi(
        <>
          <AssistantColumn projectId={ALPHA} />
          <Flags />
        </>,
      )
      await expectActive("Grid capacity")
      await waitFor(() => expect(ScriptedEventSource.instances.length).toBeGreaterThan(0))
      await waitFor(() =>
        expect(http.requests.filter((r) => r.path === viewPath("s1")).length).toBeGreaterThan(1),
      )
    }

    it("opens the network behind the active tab and flags its Results section", async () => {
      await openWithActiveReport()
      act(() => ScriptedEventSource.instances.at(-1)!.emit(chartRef(), "6-0"))
      await waitFor(() => expect(screen.getByTestId("flags")).toHaveTextContent("results"))
      expect(stageKeys(ALPHA)).toEqual([refKey(refOf(REPORT)), refKey(refOf(NET))])
      expect(focusedRef(useLayoutStore.getState())).toEqual(refOf(REPORT))
    })

    it("does not flag a network already on screen on Results", async () => {
      await openWithActiveReport()
      const hide = show(tabKey(NET), "results")
      act(() => ScriptedEventSource.instances.at(-1)!.emit(chartRef(), "6-0"))
      await waitFor(() => expect(stageKeys(ALPHA)).toHaveLength(2))
      expect(screen.getByTestId("flags")).toBeEmptyDOMElement()
      hide()
    })
  })

  it("brings the assistant forward when a message is requested", () => {
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, mobileView: "editor" },
    })
    act(() => requestChatMessage(ALPHA, "hi"))
    expect(useLayoutStore.getState().frame.mobileView).toBe("chat")
    expect(useActiveSessions.getState().pendingMessage[ALPHA]).toBe("hi")
  })

  it("leaves this project alone when a new-chat request targets another", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    act(() => requestNewChat(BETA))

    await new Promise((resolve) => setTimeout(resolve, 20))
    await expectActive("Grid capacity")
  })

  it("keeps History but no title or New conversation button when no chat is open", async () => {
    routes({ sessions: TWO })
    useActiveSessions.setState({ activeSessions: { [ALPHA]: null } })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    const header = await screen.findByTestId("assistant-header")
    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()

    expect(within(header).getByRole("button", { name: "History" })).toBeInTheDocument()
    expect(within(header).queryByText("New chat")).toBeNull()
    expect(within(header).queryByRole("button", { name: "New conversation" })).toBeNull()
    await openHistory()
    expect(await screen.findByRole("option", { name: /Grid capacity/ })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: /Cost curve/ })).toBeInTheDocument()
  })

  it("renders the first-send handoff in one frame: the message and titled header, no loader", async () => {
    routes({ sessions: [] })
    const s9 = session("s9", "Grid study")
    const client = testQueryClient()
    // The column's other reads are already answered, so only the handoff is on trial.
    for (const key of ["agent-sessions", "agent-session", "auth", "project"]) {
      client.setQueryDefaults([key], { gcTime: Infinity })
    }
    client.setQueryData(authKeys.version(), { ...VERSION, agent: "ready" })
    client.setQueryData(authKeys.me(), {
      id: ME,
      username: "alice",
      role: "member",
      status: "active",
      created_at: "2025-01-01T00:00:00Z",
    })
    client.setQueryData(agentKeys.sessionList(projectFilterQ(ALPHA)), [s9])
    seedSessionView(client, view(s9), {
      messageId: "m9",
      content: "Plan my grid",
    })
    useActiveSessions.setState({ activeSessions: { [ALPHA]: "s9" } })
    renderApp(<AssistantColumn projectId={ALPHA} />, { client, stub: http })
    expect(screen.getByText("Plan my grid")).toBeInTheDocument()
    expect(
      within(screen.getByTestId("assistant-header")).getByText("Grid study"),
    ).toBeInTheDocument()
    expect(screen.queryByTestId("panel-loading")).not.toBeInTheDocument()
  })

  it("keeps the composer across a remount when the persisted choice is null", async () => {
    routes({ sessions: TWO })
    useActiveSessions.setState({ activeSessions: { [ALPHA]: null } })
    const { unmount } = renderUi(<AssistantColumn projectId={ALPHA} />)
    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    await expectActive(null)
    unmount()
    renderUi(<AssistantColumn projectId={ALPHA} />)
    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
  })

  it("carries no chat toggle, plus or chat menu in its header", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await screen.findByRole("button", { name: "History" })
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Chat menu" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /hide chat/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /show chat/i })).not.toBeInTheDocument()
  })

  it("renders the unconfigured gate through Empty for a local-mode user with no sessions, opening Settings", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_page" })
    renderUi(
      <>
        <AssistantColumn projectId={ALPHA} />
        <PathProbe />
      </>,
    )

    expect(await screen.findByText("No model connected")).toBeInTheDocument()
    expect(screen.queryByText("Assistant not configured")).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Connect a model" }))
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/settings\/assistant-model$/)
  })

  it("shows a disabled composer with no model picker and a disabled Send at the gate", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_page" })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("No model connected")).toBeInTheDocument()
    const box = screen.getByPlaceholderText("No working model yet")
    expect(box).toBeDisabled()
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
    expect(screen.queryByTitle(/model/i)).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Manage models" })).toBeInTheDocument()
  })

  it("shows the loading skeleton and no history button while the gate is undecided", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_page" })
    holdBack(SESSIONS_PATH, 300)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByTestId("panel-loading")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "History" })).not.toBeInTheDocument()
    expect(await screen.findByText("No model connected")).toBeInTheDocument()
  })

  it("shows the loading state, with no ready status or history, while a configured list loads", async () => {
    routes({})
    holdBack(SESSIONS_PATH, 300)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByTestId("panel-loading")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "History" })).not.toBeInTheDocument()
  })

  it("does not claim a missing model when only pixi is missing", async () => {
    routes({ pixiAvailable: false })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await screen.findByText("pixi not found")
    expect(screen.queryByPlaceholderText("No working model yet")).not.toBeInTheDocument()
    expect(screen.queryByText(/enable a model/i)).not.toBeInTheDocument()
    expect(screen.getByRole("textbox")).toBeDisabled()
  })

  it("opens no dialog on its own for an unconfigured local user", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_page" })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("No model connected")).toBeInTheDocument()
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("shows the composer and no gate when a model is connected", async () => {
    routes({ modelManagement: "settings_page" })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    expect(screen.queryByText("No model connected")).not.toBeInTheDocument()
    expect(screen.queryByText("pixi not found")).not.toBeInTheDocument()
  })

  it("blocks the composer with a pixi notice when pixi is missing", async () => {
    routes({ pixiAvailable: false })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("pixi not found")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Install pixi" })).toHaveAttribute(
      "href",
      "https://pixi.sh/latest/installation/",
    )
    expect(screen.queryByText("Assistant not configured")).not.toBeInTheDocument()
    expect(screen.queryByText("What should we look at?")).not.toBeInTheDocument()
  })

  it("shows the pixi notice below the connect button when both are missing", async () => {
    routes({
      agent: "unconfigured",
      modelManagement: "settings_page",
      pixiAvailable: false,
    })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("pixi not found")).toBeInTheDocument()
    expect(screen.getByText("No model connected")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Connect a model" })).toBeInTheDocument()
  })

  it("keeps an existing session readable with a disabled composer when unconfigured", async () => {
    routes({
      agent: "unconfigured",
      modelManagement: "admin_page",
      sessions: [session("s1", "Grid capacity", ALPHA)],
    })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await expectActive("Grid capacity")
    expect(screen.queryByText("Configure a model")).not.toBeInTheDocument()
    const composer = await screen.findByPlaceholderText("No working model yet")
    expect(composer).toBeDisabled()
    expect(screen.getByRole("link", { name: "Manage models" })).toHaveAttribute(
      "href",
      "/admin/models",
    )
  })

  it("keeps an existing session readable with no pixi notice when pixi is missing", async () => {
    routes({
      pixiAvailable: false,
      sessions: [session("s1", "Grid capacity", ALPHA)],
    })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await expectActive("Grid capacity")
    expect(screen.queryByText("pixi not found")).not.toBeInTheDocument()
  })

  describe("while an existing chat's list loads", () => {
    const GATE_TEXTS = [
      "No model connected",
      "Configure a model",
      "Assistant not configured",
      "pixi not found",
    ]

    /** Render with the list held back, recording every DOM state until the chat title shows. */
    const renderHeld = async (setup: SetupOptions) => {
      routes({ ...setup, sessions: [session("s1", "Grid capacity", ALPHA)] })
      holdBack(SESSIONS_PATH, 300)
      let sawGate = false
      let sawPlaceholder = false
      const record = () => {
        const text = document.body.textContent ?? ""
        if (GATE_TEXTS.some((t) => text.includes(t))) sawGate = true
        if (screen.queryByTestId("panel-loading")) {
          sawPlaceholder = true
        }
      }
      const observer = new MutationObserver(record)
      observer.observe(document.body, {
        subtree: true,
        childList: true,
        characterData: true,
      })
      try {
        renderUi(<AssistantColumn projectId={ALPHA} />)
        await expectActive("Grid capacity")
      } finally {
        observer.disconnect()
      }
      return { sawGate, sawPlaceholder }
    }

    it("shows the placeholder, never the model gate, on an unconfigured instance", async () => {
      const seen = await renderHeld({
        agent: "unconfigured",
        modelManagement: "admin_page",
      })
      expect(seen).toEqual({ sawGate: false, sawPlaceholder: true })
    })

    it("shows the placeholder, never the pixi notice, when pixi is missing", async () => {
      const seen = await renderHeld({ pixiAvailable: false })
      expect(seen).toEqual({ sawGate: false, sawPlaceholder: true })
    })
  })

  it("throws a failing session list to the boundary, not the gate, when unconfigured", async () => {
    routes({ agent: "unconfigured", modelManagement: "admin_page" })
    http.route(SESSIONS_PATH, { detail: "Session store is down" }, 500)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("Session store is down")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^retry$/i })).toBeInTheDocument()
    expect(screen.queryByText("Configure a model")).not.toBeInTheDocument()
  })

  it("shows the same gate, linked to Admin > Models, for a server admin", async () => {
    routes({ agent: "unconfigured", modelManagement: "admin_page" })
    renderUi(
      <>
        <AssistantColumn projectId={ALPHA} />
        <Routes>
          <Route path="/admin/models" element={<div>ADMIN MODELS PAGE</div>} />
        </Routes>
      </>,
    )

    expect(await screen.findByText("Configure a model")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Manage models" }))
    expect(await screen.findByText("ADMIN MODELS PAGE")).toBeInTheDocument()
  })

  it("shows an unlinked gate for a member on a server", async () => {
    routes({ agent: "unconfigured" })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument()
    expect(screen.getByText("Ask your admin to enable a model.")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /model|connect/i })).not.toBeInTheDocument()
  })

  it("shows the one-line prompt, not a hero heading, when the project has no sessions", async () => {
    routes({ sessions: [] })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    expect(screen.queryByRole("heading")).not.toBeInTheDocument()
  })

  it("shows no prompt line once a session is open", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await expectActive("Grid capacity")
    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByText("What should we look at?")).not.toBeInTheDocument()
  })
})

describe("AssistantColumn header", () => {
  const status = () => screen.getByTestId("assistant-status")

  it("shows neither the name nor the ready phrase, only History and New conversation", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    const header = await screen.findByTestId("assistant-header")
    await expectActive("Grid capacity")
    await screen.findByPlaceholderText(/ask/i)
    expect(within(header).queryByText("Assistant")).not.toBeInTheDocument()
    expect(within(header).getByRole("button", { name: "History" })).toBeInTheDocument()
    expect(within(header).getByRole("button", { name: "New conversation" })).toBeInTheDocument()
    expect(status()).toHaveAttribute("aria-live", "polite")
  })

  it("shows the active session's name in the header and renames it from its menu", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    const header = await screen.findByTestId("assistant-header")

    const trigger = await within(header).findByRole("button", {
      name: "Grid capacity",
    })
    await userEvent.click(trigger)
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await screen.findByRole("textbox", { name: "Session name" })
    // The menu stays mounted during rename so its focus restore cannot blur the input.
    expect(trigger).toBeInTheDocument()
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed title{Enter}")

    await waitFor(() =>
      expect(
        http.requests.find((r) => r.method === "PATCH" && r.path === "/api/v1/agent/sessions/s1")
          ?.body,
      ).toEqual({ name: "Renamed title" }),
    )
  })

  it("opens the shared delete confirm from the title menu", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    const header = await screen.findByTestId("assistant-header")

    await userEvent.click(await within(header).findByRole("button", { name: "Grid capacity" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }))

    expect(await screen.findByText("Delete chat?")).toBeInTheDocument()
  })

  it("gives a viewer a plain title with no menu", async () => {
    routes({ sessions: TWO })
    http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha", "viewer"))
    renderUi(<AssistantColumn projectId={ALPHA} />)
    const header = await screen.findByTestId("assistant-header")

    expect(await within(header).findByText("Grid capacity")).toBeInTheDocument()
    expect(within(header).queryByRole("button", { name: "Grid capacity" })).not.toBeInTheDocument()
  })

  it("orders History before New conversation", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    const header = await screen.findByTestId("assistant-header")
    await within(header).findByText("Grid capacity")

    const names = within(header)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label"))
    expect(names.indexOf("History")).toBeGreaterThanOrEqual(0)
    expect(names.indexOf("History")).toBeLessThan(names.indexOf("New conversation"))
  })

  it("opens the empty composer from the New conversation button", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await userEvent.click(screen.getByRole("button", { name: "New conversation" }))

    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    await expectActive(null)
  })

  it("disables New conversation for a viewer", async () => {
    routes({ sessions: TWO })
    http.route(`/api/v1/projects/${ALPHA}`, project(ALPHA, "Alpha", "viewer"))
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    expect(screen.getByRole("button", { name: "New conversation" })).toBeDisabled()
  })

  it("switches to writing the document while a stream runs save_document", async () => {
    const s1 = session("s1", "Grid capacity", ALPHA)
    routes({ sessions: [s1] })
    http.route(
      viewPath("s1"),
      view(s1, {
        messages: [
          userMessage("report", { id: "u1" }),
          assistantMessage({ id: "m2", status: "streaming" }),
        ],
      }),
      200,
    )
    ScriptedEventSource.script = [
      {
        event: "part",
        message_id: "m2",
        index: 0,
        part: toolCall("t1", "save_document"),
      },
    ]
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await waitFor(() => expect(status()).toHaveTextContent("writing the document"))
  })

  it("says waiting for you with an open ask", async () => {
    const s1 = session("s1", "Grid capacity", ALPHA)
    routes({ sessions: [s1] })
    http.route(
      viewPath("s1"),
      view(s1, {
        messages: [userMessage("go", { id: "u1" }), askMessage([textCard])],
      }),
      200,
    )
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await waitFor(() => expect(status()).toHaveTextContent("waiting for you"))
  })

  it("says not set up when the assistant is gated", async () => {
    routes({ agent: "unconfigured", modelManagement: "settings_page" })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    await screen.findByText("No model connected")
    expect(status()).toHaveTextContent("not set up")
  })

  it("lists the sessions behind History and selecting one switches the thread", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await openHistory()
    expect(screen.getByRole("option", { name: /Grid capacity/ })).toBeInTheDocument()
    await userEvent.click(screen.getByRole("option", { name: /Cost curve/ }))

    await expectActive("Cost curve")
    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "GET" && r.path === viewPath("s2"))).toBe(true),
    )
  })

  it("opens the composer from New conversation for an editor", async () => {
    routes({ sessions: TWO })
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await expectActive("Grid capacity")

    await startNewConversation()

    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    await expectActive(null)
  })
})

describe("hidden chat status pill", () => {
  const streaming = () => {
    const s1 = session("s1", "Grid capacity", ALPHA)
    routes({ sessions: [s1] })
    http.route(
      viewPath("s1"),
      view(s1, {
        messages: [
          userMessage("go", { id: "u1" }),
          assistantMessage({ id: "m2", status: "streaming" }),
        ],
      }),
      200,
    )
    ScriptedEventSource.script = [
      {
        event: "part",
        message_id: "m2",
        index: 0,
        part: toolCall("t1", "run_python"),
      },
    ]
  }
  const hide = (chatHidden: boolean) =>
    useLayoutStore.setState({ frame: { ...DEFAULT_FRAME, chatHidden } })

  it("shows what the agent is doing, stops it, and leaves when the chat shows again", async () => {
    streaming()
    hide(true)
    http.route("/api/v1/agent/sessions/s1/cancel", { cancelled: true })
    renderUi(<AssistantColumn projectId={ALPHA} />)

    const pill = await screen.findByText("Agent is running code")
    expect(pill.closest('[role="status"]')!.parentElement).toBe(document.body)
    await userEvent.click(
      within(pill.closest("[role=status]") as HTMLElement).getByRole("button", {
        name: "Stop",
      }),
    )
    await waitFor(() =>
      expect(
        http.requests.some(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/cancel",
        ),
      ).toBe(true),
    )

    act(() => hide(false))
    await waitFor(() => expect(screen.queryByText("Agent is running code")).toBeNull())
  })

  it("shows while the window closes the chat, and not while it floats", async () => {
    streaming()
    const width = window.innerWidth
    window.innerWidth = 800
    try {
      useLayoutStore.getState().setActiveProject(ALPHA)
      useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: ALPHA })
      renderUi(<AssistantColumn projectId={ALPHA} />)
      await screen.findByText("Agent is running code")
      act(() => useLayoutStore.getState().setFloating({ chat: true }))
      expect(screen.queryByText("Agent is running code")).toBeNull()
    } finally {
      window.innerWidth = width
      // No frame here to clear it for the next test.
      useLayoutStore.getState().setFloating({ chat: false })
    }
  })

  it("shows no pill while the chat shows", async () => {
    streaming()
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await waitFor(() =>
      expect(screen.getByTestId("assistant-status")).toHaveTextContent("running code"),
    )
    expect(screen.queryByText("Agent is running code")).toBeNull()
  })

  it("offers no Stop while the agent only watches a run", async () => {
    const s1 = session("s1", "Grid capacity", ALPHA)
    routes({ sessions: [s1] })
    http.route(
      viewPath("s1"),
      view(s1, {
        monitors: [
          {
            id: "mon-1",
            kind: "run",
            subject_id: "run-1",
            name: "cfg.yaml",
            state: "armed",
            started_at: "2025-01-01T00:00:00Z",
            run_status: "RUNNING",
          },
        ],
      }),
      200,
    )
    hide(true)
    renderUi(<AssistantColumn projectId={ALPHA} />)

    const pill = await screen.findByText("Agent is watching the run")
    expect(
      within(pill.closest("[role=status]") as HTMLElement).queryByRole("button", { name: "Stop" }),
    ).toBeNull()
  })

  it("shows no pill while the agent is idle", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    hide(true)
    renderUi(<AssistantColumn projectId={ALPHA} />)
    await waitFor(() => expect(screen.getByTestId("assistant-status")).toHaveTextContent("ready"))
    expect(screen.queryByText(/^Agent is/)).toBeNull()
  })

  it("shows no pill on mobile", async () => {
    streaming()
    hide(true)
    const width = window.innerWidth
    window.innerWidth = 500
    try {
      renderUi(<AssistantColumn projectId={ALPHA} />)
      await waitFor(() =>
        expect(screen.getByTestId("assistant-status")).toHaveTextContent("running code"),
      )
      expect(screen.queryByText("Agent is running code")).toBeNull()
    } finally {
      window.innerWidth = width
    }
  })
})

describe("agent shortcuts", () => {
  const cancelled = () =>
    http.requests.some((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/cancel")
  const renderLive = async () => {
    const s1 = session("s1", "Grid capacity", ALPHA)
    routes({ sessions: [s1] })
    http.route(
      viewPath("s1"),
      view(s1, {
        messages: [
          userMessage("go", { id: "u1" }),
          assistantMessage({ id: "m2", status: "streaming" }),
        ],
      }),
      200,
    )
    ScriptedEventSource.script = [
      {
        event: "part",
        message_id: "m2",
        index: 0,
        part: toolCall("t1", "run_python"),
      },
    ]
    http.route("/api/v1/agent/sessions/s1/cancel", { cancelled: true })
    renderUi(
      <>
        <ShortcutHost />
        <AssistantColumn projectId={ALPHA} />
      </>,
    )
    await waitFor(() =>
      expect(screen.getByTestId("assistant-status")).toHaveTextContent("running code"),
    )
  }

  it("stops a live reply on Esc", async () => {
    await renderLive()
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(cancelled()).toBe(true))
  })

  it("leaves Esc to an open dialog that holds the focus", async () => {
    await renderLive()
    const dialog = document.body.appendChild(document.createElement("div"))
    dialog.setAttribute("role", "dialog")
    dialog.appendChild(document.createElement("button")).focus()
    await userEvent.keyboard("{Escape}")
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(cancelled()).toBe(false)
    dialog.remove()
  })

  it("stops a live reply on Esc while a non-modal popover stays open elsewhere", async () => {
    await renderLive()
    const popover = document.body.appendChild(document.createElement("div"))
    popover.setAttribute("role", "dialog")
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(cancelled()).toBe(true))
    popover.remove()
  })

  it("leaves Esc to an earlier listener that claimed it, as the layers drawer does", async () => {
    await renderLive()
    const claim = (e: KeyboardEvent) => e.preventDefault()
    document.addEventListener("keydown", claim)
    await userEvent.keyboard("{Escape}")
    await new Promise((resolve) => setTimeout(resolve, 20))
    document.removeEventListener("keydown", claim)
    expect(cancelled()).toBe(false)
  })

  it("leaves Esc to the region selector that cancels with it", async () => {
    await renderLive()
    const { unmount } = render(<RegionSelector onDone={() => {}} />)
    await userEvent.keyboard("{Escape}")
    await new Promise((resolve) => setTimeout(resolve, 20))
    unmount()
    expect(cancelled()).toBe(false)
  })

  it("does nothing on Esc when no reply is live", async () => {
    routes({ sessions: [session("s1", "Grid capacity", ALPHA)] })
    renderUi(
      <>
        <ShortcutHost />
        <AssistantColumn projectId={ALPHA} />
      </>,
    )
    await expectActive("Grid capacity")
    await userEvent.keyboard("{Escape}")
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(cancelled()).toBe(false)
  })

  it("opens the new-chat composer on Shift+Ctrl+O", async () => {
    routes({ sessions: TWO })
    renderUi(
      <>
        <ShortcutHost />
        <AssistantColumn projectId={ALPHA} />
      </>,
    )
    await expectActive("Grid capacity")
    await userEvent.keyboard("{Control>}{Shift>}o{/Shift}{/Control}")
    expect(await screen.findByText("What should we look at?")).toBeInTheDocument()
    await expectActive(null)
  })
})
