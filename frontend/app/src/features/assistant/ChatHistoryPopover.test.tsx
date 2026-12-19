/**
 * The chat-history popover, mounted through the column that owns its trigger and session choice.
 */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useEffect, useState } from "react"
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"
import { DEFAULT_FRAME, useLayoutStore } from "@/workspace"
import { useActiveSessions } from "./sessions"
import { LIST_META, VERSION, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import type { components } from "@/lib/api/schema"
import AssistantColumn from "./AssistantColumn"
import { ChatHistoryPopover, type ChatHistorySession } from "./ChatHistoryPopover"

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

const session = (id: string, name: string, project_id: string = ALPHA) => ({
  id,
  name,
  node_models: {},
  project_id,
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
})

type AgentSessionView = components["schemas"]["AgentSessionView"]

/** The view the session's own route answers: the list item plus the fields only the view carries. */
const view = (s: ReturnType<typeof session>): AgentSessionView => ({
  ...s,
  seq: "0",
  study: false,
  monitors: [],
  messages: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
})

const viewPath = (id: string) => `/api/v1/agent/sessions/${id}`

let http: FetchStub

beforeEach(() => {
  useActiveSessions.setState({ activeSessions: {} })
  useLayoutStore.setState({
    projects: {},
    activeProjectId: null,
    frame: { ...DEFAULT_FRAME },
  })
  http = stubFetch()
  http.route("/api/v1/agent/topics", [])
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const routes = (sessions: ReturnType<typeof session>[]) => {
  http.route("/api/v1/version/", {
    ...VERSION,
    mode: "server",
    agent: "ready",
  })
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
  http.route(SESSIONS_PATH, sessions)
  // Every session the panel may open answers its view, since an unrouted view has no `seq`.
  for (const s of sessions) http.route(viewPath(s.id), view(s), 200)
}

const renderPanel = () => {
  return renderApp(<AssistantColumn projectId={ALPHA} />, { stub: http })
}

const TWO = [session("s1", "Grid capacity"), session("s2", "Cost curve")]

/** The header's History button. */
const historyTrigger = () => screen.getByRole("button", { name: "History" })

/** Open the chat-history popover from the header trigger. */
const openHistory = async () => userEvent.click(historyTrigger())

/** The thread (or composer) has mounted, so the session list has loaded and the active one is resolved. */
const ready = async () => {
  await screen.findByRole("button", { name: "History" })
  await screen.findByPlaceholderText(/ask/i)
}

describe("ChatHistoryPopover", () => {
  const NOW = Date.now()
  const DAY = 24 * 60 * 60 * 1000
  const agoIso = (ms: number) => new Date(NOW - ms).toISOString()

  const sessionAt = (id: string, name: string, updatedAt: string) => ({
    ...session(id, name),
    updated_at: updatedAt,
  })

  const GROUPED = [
    sessionAt("s1", "Grid capacity", agoIso(0)),
    sessionAt("s2", "Cost curve", agoIso(DAY)),
    sessionAt("s3", "Old scenario", agoIso(400 * DAY)),
  ]

  it("keeps the popover closed behind the History trigger", async () => {
    routes([session("s1", "Grid capacity")])
    renderPanel()
    await ready()

    expect(historyTrigger()).toHaveAttribute("aria-expanded", "false")
  })

  it("opens a listbox grouped by day, with the active option selected", async () => {
    routes(GROUPED)
    renderPanel()
    await ready()

    await openHistory()
    const listbox = await screen.findByRole("listbox", { name: "Chats" })
    expect(within(listbox).getByRole("group", { name: "Today" })).toBeInTheDocument()
    expect(within(listbox).getByRole("group", { name: "Yesterday" })).toBeInTheDocument()
    expect(within(listbox).getAllByRole("group")).toHaveLength(3)
    expect(within(listbox).getByRole("option", { name: /Grid capacity/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(within(listbox).getByRole("option", { name: /Cost curve/ })).toHaveAttribute(
      "aria-selected",
      "false",
    )
  })

  it("marks only the current chat row with aria-current", async () => {
    routes(GROUPED)
    renderPanel()
    await ready()

    await openHistory()
    const listbox = await screen.findByRole("listbox", { name: "Chats" })
    expect(within(listbox).getByRole("option", { name: /Grid capacity/ })).toHaveAttribute(
      "aria-current",
      "true",
    )
    expect(within(listbox).getByRole("option", { name: /Cost curve/ })).not.toHaveAttribute(
      "aria-current",
    )
  })

  it("narrows options by search, and shows No chats match for no hits", async () => {
    routes(TWO)
    renderPanel()
    await ready()

    await openHistory()
    const search = await screen.findByRole("textbox", { name: "Search chats" })
    await userEvent.type(search, "cost")

    expect(screen.getByRole("option", { name: /Cost curve/ })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /Grid capacity/ })).not.toBeInTheDocument()

    await userEvent.clear(search)
    await userEvent.type(search, "nothing matches this")
    expect(screen.getByText("No chats match")).toBeInTheDocument()
  })

  it("selects the next session with ArrowDown then Enter", async () => {
    routes(TWO)
    renderPanel()
    await ready()

    await openHistory()
    await screen.findByRole("textbox", { name: "Search chats" })
    await userEvent.keyboard("{ArrowDown}")
    await userEvent.keyboard("{Enter}")

    await openHistory()
    expect(await screen.findByRole("option", { name: /Cost curve/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
  })

  it("switches the open session and closes the popover when an option is clicked", async () => {
    routes(TWO)
    renderPanel()
    await ready()

    await openHistory()
    await userEvent.click(await screen.findByRole("option", { name: /Cost curve/ }))

    await waitFor(() =>
      expect(screen.queryByRole("listbox", { name: "Chats" })).not.toBeInTheDocument(),
    )
    await openHistory()
    expect(await screen.findByRole("option", { name: /Cost curve/ })).toHaveAttribute(
      "aria-selected",
      "true",
    )
  })

  it("shows the unfiltered total in the footer, unchanged by the search filter", async () => {
    routes(TWO)
    renderPanel()
    await ready()

    await openHistory()
    expect(await screen.findByText("All chats (2)")).toBeInTheDocument()

    await userEvent.type(await screen.findByRole("textbox", { name: "Search chats" }), "cost")
    expect(screen.getByText("All chats (2)")).toBeInTheDocument()
  })

  it("reads No chats yet in the popover when the project has none", async () => {
    routes([])
    renderPanel()
    await ready()

    await openHistory()
    expect(await screen.findByText("No chats yet")).toBeInTheDocument()
  })
})

describe("ChatHistoryPopover highlight", () => {
  const S1 = session("s1", "Grid capacity")
  const S2 = session("s2", "Cost curve")
  const S3 = session("s3", "Cost model")
  const THREE = [S1, S2, S3]

  /** The Host's sessions setter, so a test can swap in a new array as a refetch would. */
  let setSessions: (sessions: ChatHistorySession[]) => void = () => {}
  let onSelect = vi.fn()

  function Host() {
    const [sessions, set] = useState<ChatHistorySession[]>(THREE)
    useEffect(() => {
      setSessions = set
    }, [])
    return (
      <ChatHistoryPopover
        sessions={sessions}
        activeId="s1"
        canEdit
        trigger={<button type="button">Grid capacity</button>}
        onSelect={onSelect}
        onNewChat={() => {}}
      />
    )
  }

  const openPopover = async () => {
    renderApp(<Host />, { stub: http })
    await userEvent.click(screen.getByText("Grid capacity"))
    return screen.findByRole("textbox", { name: "Search chats" })
  }

  const swap = (sessions: ChatHistorySession[]) => act(() => setSessions(sessions))

  beforeEach(() => {
    onSelect = vi.fn()
  })

  it("highlights the active chat on open", async () => {
    const search = await openPopover()
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
  })

  it("highlights the active chat when the search matches it", async () => {
    const search = await openPopover()
    await userEvent.type(search, "grid")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
  })

  it("highlights the first match when the search filters out the active chat", async () => {
    const search = await openPopover()
    await userEvent.type(search, "cost")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s2")
  })

  it("highlights the active chat again after a close and reopen", async () => {
    await openPopover()
    await userEvent.keyboard("{ArrowDown}{Escape}")
    await userEvent.click(screen.getByText("Grid capacity"))

    const search = await screen.findByRole("textbox", { name: "Search chats" })
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
  })

  it("drops a pick made under an earlier search when the search changes back", async () => {
    const search = await openPopover()
    await userEvent.type(search, "cost")
    await userEvent.keyboard("{ArrowDown}")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.type(search, "x{Backspace}")

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s2")
  })

  it("keeps the highlight on its chat when a session is renamed", async () => {
    const search = await openPopover()
    await userEvent.keyboard("{ArrowDown}{ArrowDown}")
    swap([{ ...S1, name: "Grid capacity 2030" }, S2, S3])

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.keyboard("{Enter}")
    expect(onSelect).toHaveBeenCalledWith("s3")
  })

  it("keeps the highlight on its chat when the list is reordered, and moves from its new row", async () => {
    const search = await openPopover()
    await userEvent.keyboard("{ArrowDown}{ArrowDown}")
    swap([S3, S1, S2])

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.keyboard("{ArrowUp}")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.keyboard("{Enter}")
    expect(onSelect).toHaveBeenCalledWith("s3")
  })

  it("falls back to the active chat when the highlighted one leaves the list", async () => {
    const search = await openPopover()
    await userEvent.keyboard("{ArrowDown}")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s2")
    swap([S1, S3])

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
    await userEvent.keyboard("{Enter}")
    expect(onSelect).toHaveBeenCalledWith("s1")
  })
})
