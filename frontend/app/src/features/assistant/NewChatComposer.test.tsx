/**
 * The no-session composer creates the session on the first send and hands the
 * project id back to the parent.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useEffect, useState } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { QueryClient } from "@tanstack/react-query"
import type { components } from "@/lib/api/schema"
import { useAuth } from "@/lib/stores/auth"
import {
  ME,
  PROJECT as PROJECT_FIXTURE,
  renderApp,
  stubFetch,
  testQueryClient,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import { useDialogStore } from "@/lib/stores/dialogs"
import { clearChatDraft, newChatDraftKey, peekChatDraft, sessionDraftKey } from "./drafts"
import { useActiveSessions } from "./sessions"
import { focusedReportId, useLayoutStore } from "@/workspace"
import { seedTabs } from "@/workspace/layout/test-support"
import { NewChatComposer } from "./NewChatComposer"

let modelManagement: "admin_page" | "settings_page" | null = null
let agent: "ready" | "unconfigured" = "ready"

let http: FetchStub
let client: QueryClient
let authMode: string | undefined

function AuthProbe() {
  const { mode } = useAuth()
  useEffect(() => {
    authMode = mode
  }, [mode])
  return null
}

/** Mounts the composer under the real `AuthProvider`, once the routed version and user have resolved. */
const mountComposer = async (
  props: React.ComponentProps<typeof NewChatComposer>,
  ui?: React.ReactElement,
) => {
  authMode = undefined
  const view = renderApp(
    <>
      <AuthProbe />
      {ui ?? <NewChatComposer {...props} />}
    </>,
    {
      stub: http,
      client,
      auth: {
        version: {
          agent,
          model_management: modelManagement,
        },
        me: ME,
      },
    },
  )
  await waitFor(() => expect(authMode).toBe("authenticated"))
  return view
}

const renderComposer = (props: React.ComponentProps<typeof NewChatComposer>) => mountComposer(props)

const PROJECT = "p1"
const NEW_PROJECT = "p9"
const REPORT_ID = "r1"

const SESSIONS_PATH = "/api/v1/agent/sessions/"
const sessionView = (
  over: Partial<components["schemas"]["AgentSessionView"]> = {},
): components["schemas"]["AgentSessionView"] => ({
  id: "s9",
  name: "New session",
  node_models: {},
  project_id: PROJECT,
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  seq: "0",
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  ...over,
})

/** The session creates and message posts the composer sent, in request order. */
const creates = () => http.requests.filter((r) => r.method === "POST" && r.path === SESSIONS_PATH)
const posts = () =>
  http.requests.filter(
    (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s9/messages",
  )
const projectCreates = () =>
  http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/")
const errorToasts = () => toasts().filter((t) => t.kind === "error")

const failCreate = () => http.route(SESSIONS_PATH, { detail: "boom" }, 500)
const routeCreate = () => http.route(SESSIONS_PATH, sessionView(), 200)
const failPost = () => http.route("/api/v1/agent/sessions/s9/messages", { detail: "boom" }, 500)

/** Seeds two groups: a report focused on the right, a network open on the left. */
function seedTwoGroups() {
  seedTabs([{ kind: "network", path: "a.nc", projectId: PROJECT }])
  const store = useLayoutStore.getState()
  store.newGroup({ kind: "report", id: REPORT_ID }, "right", null, {
    kind: "report",
    reportId: REPORT_ID,
    projectId: PROJECT,
  })
}

beforeEach(() => {
  http = stubFetch()
  client = testQueryClient()
  useDialogStore.setState({ open: null })
  modelManagement = null
  agent = "ready"
  clearChatDraft(newChatDraftKey())
  routeCreate()
  http.route("/api/v1/agent/sessions/s9/messages", { message_id: "m9" }, 200)
  http.route("/api/v1/projects/", { ...PROJECT_FIXTURE, id: NEW_PROJECT }, 200)
  useActiveSessions.setState({ activeSessions: {} })
})

afterEach(() => {
  useLayoutStore.setState({ projects: {}, activeProjectId: null })
})

describe("NewChatComposer", () => {
  it("renders a one-line prompt, no hero heading and no autofocus", async () => {
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByText("What should we look at?")).toBeTruthy()
    expect(screen.queryByRole("heading")).toBeNull()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).not.toHaveFocus()

    expect(
      screen.queryByText("Ask about this project's networks, or have a report written."),
    ).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
    expect(document.querySelector(".lucide-sparkles")).toBeNull()
  })

  it("disables the composer with no working model and links an admin to the settings", async () => {
    agent = "unconfigured"
    modelManagement = "admin_page"
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByPlaceholderText("No working model yet")).toBeDisabled()
    expect(screen.getByRole("link", { name: "Manage models" })).toHaveAttribute(
      "href",
      "/admin/models",
    )
  })

  it("points a user managing models in Settings there, and anyone else to an admin", async () => {
    agent = "unconfigured"
    modelManagement = "settings_page"
    const { unmount } = await renderComposer({
      projectId: PROJECT,
      onStarted: vi.fn(),
    })
    expect(screen.getByRole("link", { name: "Manage models" })).toHaveAttribute(
      "href",
      "/settings/assistant-model",
    )
    unmount()

    modelManagement = null
    client = testQueryClient()
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
    expect(screen.getByText("Ask an admin to enable a model")).toBeTruthy()
    expect(screen.queryByRole("link", { name: "Manage models" })).toBeNull()
  })

  it("renders no attach or dictate button", async () => {
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })
    expect(await screen.findByRole("button", { name: "Send" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Attach" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Dictate" })).toBeNull()
  })

  it("renders no model control", async () => {
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    expect(screen.queryByRole("button", { name: /model/i })).toBeNull()
  })

  it("creates a session and hands back the id and text on send", async () => {
    const onStarted = vi.fn(() => posts().length)
    await renderComposer({ projectId: PROJECT, onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
    expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT }])
    expect(projectCreates()).toHaveLength(0)
    expect(http.requests.indexOf(creates()[0])).toBeLessThan(http.requests.indexOf(posts()[0]))
    expect(posts().map((r) => r.body)).toEqual([
      { content: "First question", context: { stage: null, focused: null } },
    ])
    expect(onStarted).toHaveReturnedWith(1)
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBe("s9")
  })

  it("toasts a rejected post, still opens the session and keeps the text as its draft", async () => {
    failPost()
    const onStarted = vi.fn()
    await renderComposer({ projectId: PROJECT, onStarted })

    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Lost text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(PROJECT))
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBe("s9")
    expect(peekChatDraft(sessionDraftKey("s9"))).toBe("Lost text")
  })

  it("keeps the text and skips onStarted when the create fails", async () => {
    failCreate()
    const onStarted = vi.fn()
    await renderComposer({ projectId: PROJECT, onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(errorToasts()).toHaveLength(1))
    expect(onStarted).not.toHaveBeenCalled()
    expect(posts()).toHaveLength(0)
    expect(useActiveSessions.getState().activeSessions[PROJECT]).toBeUndefined()
    expect(box).toHaveValue("Kept text")
  })

  it("posts the on-screen context with the first message and creates the session without a report id", async () => {
    seedTwoGroups()
    await renderComposer({ projectId: PROJECT, onStarted: vi.fn() })

    expect(screen.queryByRole("button", { name: /unbind report/i })).toBeNull()
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(posts()).toHaveLength(1))
    expect(creates().map((r) => r.body)).toEqual([{ project_id: PROJECT }])
    expect(posts()[0].body).toMatchObject({
      content: expect.stringContaining("Hello"),
      context: {
        focused: 2,
        stage: {
          type: "split",
          children: [
            {
              size: 50,
              node: {
                type: "pane",
                active: 0,
                tabs: [expect.objectContaining({ kind: "network", id: "a.nc" })],
              },
            },
            {
              size: 50,
              node: {
                type: "pane",
                active: 0,
                tabs: [expect.objectContaining({ kind: "report", id: REPORT_ID })],
              },
            },
          ],
        },
      },
    })
    expect(focusedReportId(PROJECT)).toBe(REPORT_ID)
  })
})

let switchProject: (id: string) => void = () => {}

/** The composer for one project, switchable in place the way the panel's project route does. */
function ProjectSwitcher({
  initial,
  onStarted,
}: {
  initial: string
  onStarted: (projectId: string) => void
}) {
  const [id, setId] = useState(initial)
  useEffect(() => {
    switchProject = setId
  }, [])
  return <NewChatComposer key={id} projectId={id} onStarted={onStarted} />
}

describe("NewChatComposer draft stash", () => {
  // The stash is module-level, so each test owns its project ids.
  it("keeps a draft per project across a switch and back", async () => {
    const onStarted = vi.fn()
    await mountComposer(
      { projectId: "dp-a", onStarted },
      <ProjectSwitcher initial="dp-a" onStarted={onStarted} />,
    )
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "For project A")

    act(() => switchProject("dp-b"))
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("")

    act(() => switchProject("dp-a"))
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("For project A")
  })

  it("clears the draft once the session is created", async () => {
    const view = await renderComposer({
      projectId: "dp-sent",
      onStarted: vi.fn(),
    })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Goes out")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(creates()).toHaveLength(1))
    view.unmount()

    await renderComposer({ projectId: "dp-sent", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("")
  })

  it("keeps the draft when the create fails", async () => {
    failCreate()
    const view = await renderComposer({
      projectId: "dp-fail",
      onStarted: vi.fn(),
    })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Retry me")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errorToasts()).toHaveLength(1))
    view.unmount()

    await renderComposer({ projectId: "dp-fail", onStarted: vi.fn() })
    expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Retry me")
  })
})

/** The new-project composer: no `projectId` prop at all. */
describe("NewChatComposer with no project yet", () => {
  it("creates a project before the session, and hands its id back on start", async () => {
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT))
    expect(projectCreates().map((r) => r.body)).toEqual([{}])
    expect(creates().map((r) => r.body)).toEqual([{ project_id: NEW_PROJECT }])
    expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT)
  })

  it("reports a failed project create without also trying to create a session", async () => {
    http.route("/api/v1/projects/", { detail: "boom" }, 500)
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    // The project-create mutation's own onError already reports this failure,
    // so the composer itself must not report it a second time.
    await waitFor(() => expect(box).toBeEnabled())
    expect(creates()).toHaveLength(0)
    expect(errorToasts()).toEqual([{ kind: "error", message: "boom" }])
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("reports a failed session create once the project it just made exists", async () => {
    failCreate()
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(errorToasts()).toHaveLength(1))
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("retries the session create after a failure without making a second project", async () => {
    failCreate()
    const onStarted = vi.fn()
    await renderComposer({ onStarted })

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errorToasts()).toHaveLength(1))

    // The retry reuses the project the first attempt already made.
    routeCreate()
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT))
    expect(projectCreates()).toHaveLength(1)
    expect(creates().map((r) => r.body)).toEqual([
      { project_id: NEW_PROJECT },
      { project_id: NEW_PROJECT },
    ])
  })

  const failThenReopen = async () => {
    failCreate()
    const onStarted = vi.fn()
    const { unmount } = await renderComposer({ onStarted })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errorToasts()).toHaveLength(1))
    unmount()
    await renderComposer({ onStarted })
    return onStarted
  }

  it("reuses that project when the restored draft is sent after leaving the page", async () => {
    const onStarted = await failThenReopen()
    routeCreate()
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(NEW_PROJECT))
    expect(projectCreates()).toHaveLength(1)
  })

  it("makes a new project once the restored draft is emptied", async () => {
    const onStarted = await failThenReopen()
    routeCreate()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.clear(box)
    await userEvent.type(box, "Another question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(onStarted).toHaveBeenCalled())
    expect(projectCreates()).toHaveLength(2)
  })

  it("makes a new project when the one it made is gone", async () => {
    http.route(SESSIONS_PATH, { detail: "No such project" }, 404)
    const onStarted = vi.fn()
    await renderComposer({ onStarted })
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(errorToasts()).toHaveLength(1))

    routeCreate()
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(onStarted).toHaveBeenCalled())
    expect(projectCreates()).toHaveLength(2)
  })
})

describe("NewChatComposer hero", () => {
  it("shows the heading and a focused composer, and no study topics", async () => {
    await renderComposer({ hero: true, onStarted: vi.fn() })

    expect(screen.getByRole("heading", { name: "What do you want to model?" })).toBeTruthy()
    expect(screen.getByPlaceholderText(/describe a question/i)).toHaveFocus()
    expect(screen.queryByRole("group", { name: "Study topics" })).toBeNull()
    expect(screen.queryByText("What should we look at?")).toBeNull()
    expect(screen.queryByTestId("assistant-header")).toBeNull()
  })

  it("keeps Send disabled until the box holds more than spaces", async () => {
    await renderComposer({ hero: true, onStarted: vi.fn() })

    const box = screen.getByPlaceholderText(/describe a question/i)
    const send = screen.getByRole("button", { name: "Send" })
    expect(send).toBeDisabled()
    await userEvent.type(box, "   {Enter}")
    expect(send).toBeDisabled()
    expect(projectCreates()).toHaveLength(0)
    await userEvent.type(box, "Hello")
    expect(send).toBeEnabled()
  })

  it("shows the footer", async () => {
    await renderComposer({ hero: true, footer: <p>the footer</p> })
    expect(screen.getByText("the footer")).toBeTruthy()
  })

  it("disables the composer with no working model", async () => {
    agent = "unconfigured"
    await renderComposer({ hero: true, onStarted: vi.fn() })

    expect(screen.getByPlaceholderText("No working model yet")).toBeDisabled()
    expect(screen.getByText("Ask an admin to enable a model")).toBeTruthy()
  })
})
