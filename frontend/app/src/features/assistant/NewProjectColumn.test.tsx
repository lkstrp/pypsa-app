/**
 * The column on the all-projects page, through the app's routes: the list sits
 * beside it, a send creates a project and lands on its page, and admin pages
 * get none.
 */
import type { ReactNode } from "react"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  EMPTY_CONTENTS,
  LIST_META,
  ME,
  PROJECT,
  renderApp,
  stubFetch,
  VERSION,
  type FetchStub,
} from "@/test/query-harness"
import { AppRoutes } from "@/App"
import "@/features/projects/ProjectsListPage"
import "@/workspace/WorkspaceShell"
import "@/features/assistant/AssistantColumn"
import "@/features/admin/AdminPage"
import "@/test/jsdom-shims"

// jsdom measures every rect as zero, so the real group would swallow the click that focuses the composer.
vi.mock("@/components/ui/resizable", () => ({
  ResizablePanelGroup: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  ResizablePanel: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  ResizableHandle: () => <div role="presentation" />,
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

const NEW_ID = "99999999-9999-9999-9999-999999999999"
const SESSION_ID = "session-9"

const ROW = { ...PROJECT, id: "p1", name: "Acme" }
const CREATED = {
  ...PROJECT,
  id: NEW_ID,
  name: "Untitled project 1",
  name_is_default: true,
}

const CREATED_SESSION = {
  id: SESSION_ID,
  name: null,
  model: "model-a",
  project_id: NEW_ID,
  monitors: [],
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const setup = (path: string, me: typeof ME = ME) => {
  let created = false
  http.route("/api/v1/version/", {
    ...VERSION,
    agent: "ready",
    agent_models: ["model-a"],
  })
  http.route("/api/v1/auth/me", me)
  http.route("/api/v1/agent/topics", [])
  http.route("/api/v1/models/", { default_model: "model-a", models: [] })
  // The switcher drops a project the list does not return, so the list grows once the POST lands.
  http.route("/api/v1/projects/", (request) => {
    if (request.method === "POST") {
      created = true
      return CREATED
    }
    const data = created ? [ROW, CREATED] : [ROW]
    return {
      data,
      meta: { ...LIST_META, total: data.length, count: data.length },
    }
  })
  http.route(`/api/v1/projects/${NEW_ID}`, CREATED)
  http.route(`/api/v1/projects/${NEW_ID}/contents`, EMPTY_CONTENTS)
  http.route(`/api/v1/projects/${NEW_ID}/networks`, { data: [] })
  http.route(`/api/v1/projects/${NEW_ID}/workflow`, {
    status: "ready",
    error: null,
    workflow_url: "https://github.com/PyPSA/pypsa-eur",
    workflow_sha: "0123456789abcdef",
    branch: "main",
  })
  http.route("/api/v1/reports/", [])
  http.route("/api/v1/maps/", [])
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route(`/api/v1/agent/sessions/${SESSION_ID}/messages`, () => ({}))
  http.route(`/api/v1/agent/sessions/${SESSION_ID}`, {
    id: SESSION_ID,
    name: "chat",
    model: "model-a",
    project_id: NEW_ID,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    seq: "0",
    monitors: [],
    messages: [
      {
        id: "m1",
        role: "user",
        parts: {
          version: 1,
          parts: [{ type: "text", text: "Let's get started" }],
        },
        parts_seq: "0",
        active: true,
        status: "complete",
        created_at: "2026-01-01T00:00:00Z",
      },
    ],
    cost: { amount: 0, currency: "EUR", unpriced: [] },
  })
  const row = CREATED_SESSION
  let sessionCreated = false
  http.route("/api/v1/agent/sessions/", (request) => {
    if (request.method === "POST") {
      sessionCreated = true
      return row
    }
    return sessionCreated ? [row] : []
  })
  renderApp(
    <>
      <AppRoutes />
      <LocationProbe />
    </>,
    { stub: http, route: path },
  )
}

describe("NewProjectColumn", () => {
  it("sits beside the projects list with the header, status and composer", async () => {
    setup("/projects")

    expect(await screen.findByText("Acme")).toBeInTheDocument()
    const header = await screen.findByTestId("assistant-header")
    expect(within(header).getByText("Assistant")).toBeInTheDocument()
    expect(screen.getByTestId("assistant-status")).toHaveTextContent("ready")
    expect(within(header).queryByRole("button", { name: "History" })).not.toBeInTheDocument()
    // No stage here, so nothing to arrange.
    expect(
      within(header).queryByRole("button", { name: "Let the assistant arrange the stage" }),
    ).not.toBeInTheDocument()
    expect(
      within(screen.getByTestId("new-project-column")).getByRole("textbox"),
    ).toBeInTheDocument()
  })

  it("creates a project on send and opens it with the conversation in the column", async () => {
    setup("/projects")

    const column = within(await screen.findByTestId("new-project-column"))
    await userEvent.type(column.getByRole("textbox"), "Let's get started")
    await userEvent.click(column.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(`/projects/${NEW_ID}`),
    )
    const posts = http.requests.filter((r) => r.method === "POST").map((r) => r.path)
    expect(posts).toEqual([
      "/api/v1/projects/",
      "/api/v1/agent/sessions/",
      `/api/v1/agent/sessions/${SESSION_ID}/messages`,
    ])
    expect(await screen.findByTestId("assistant-header")).toBeInTheDocument()
    // The column now holds the session's thread, not the new-project composer.
    expect(await screen.findByText("Let's get started")).toBeInTheDocument()
    expect(screen.queryByTestId("new-project-column")).not.toBeInTheDocument()
  })

  it("shows a busy status while the send is in flight", async () => {
    setup("/projects")
    let release = () => {}
    const held = new Promise<void>((resolve) => (release = resolve))
    http.route("/api/v1/agent/sessions/", async (request) => {
      if (request.method !== "POST") return []
      await held
      return { ...CREATED_SESSION }
    })

    const column = within(await screen.findByTestId("new-project-column"))
    await userEvent.type(column.getByRole("textbox"), "Let's get started")
    await userEvent.click(column.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(screen.getByTestId("assistant-status")).toHaveTextContent("thinking"),
    )
    release()
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(`/projects/${NEW_ID}`),
    )
  })

  it("has no column on admin pages", async () => {
    http.route("/api/v1/admin/users", { data: [], meta: LIST_META })
    setup("/admin/users", { ...ME, role: "admin" })

    expect(await screen.findByRole("heading", { name: "Administration" })).toBeInTheDocument()
    expect(screen.queryByTestId("assistant-header")).not.toBeInTheDocument()
  })
})
