/**
 * Project Home on an empty stage: the name, the palette hint and the topic
 * starters, through the real WorkspaceShell so an opened tab hides it.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { useActiveSessions } from "@/features/assistant"
import { useLayoutStore } from "@/workspace"
import WorkspaceShell from "@/workspace/WorkspaceShell"
import {
  PROJECT,
  VERSION,
  renderApp,
  routeAuth,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import ProjectHome from "./ProjectHome"
import "@/test/jsdom-shims"

const SESSION_ID = "99999999-9999-9999-9999-999999999999"
let http: FetchStub

function setup(
  role: "owner" | "viewer" = "owner",
  topics = true,
  version: Partial<typeof VERSION> = {},
) {
  http = stubFetch()
  routeAuth(http, { version })
  routeProject(http, {
    ...PROJECT,
    id: "A",
    name: "Alpha",
    effective_role: role,
  })
  http.route(
    "/api/v1/agent/topics",
    topics ? [{ id: "alpha", title: "Alpha topic", question: "What is alpha?" }] : [],
  )
  http.route(`/api/v1/agent/sessions/${SESSION_ID}/messages`, () => ({}))
  http.route("/api/v1/agent/sessions/", (request) =>
    request.method === "POST"
      ? {
          id: SESSION_ID,
          name: null,
          model: null,
          project_id: "A",
          monitors: [],
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
        }
      : [],
  )
  http.route("/api/v1/projects/", {
    data: [],
    meta: { count: 0, limit: 50, offset: 0, total: 0 },
  })
  renderApp(
    <Routes>
      <Route
        path="/projects/:projectId/*"
        element={
          <WorkspaceShell assistant={() => null} home={(id) => <ProjectHome projectId={id} />} />
        }
      />
    </Routes>,
    { route: "/projects/A", stub: http },
  )
}

beforeEach(() => {
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  useActiveSessions.setState(useActiveSessions.getInitialState(), true)
})

describe("ProjectHome", () => {
  it("shows the project name, the palette hint and the topic tiles on an empty project", async () => {
    setup()
    expect(await screen.findByRole("heading", { name: "Alpha" })).toBeInTheDocument()
    expect(screen.getByText(/Open a network, map or report with/)).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: /Alpha topic/ })).toBeEnabled()
  })

  it("starts a topic session from a tile click and makes it active", async () => {
    setup()
    await userEvent.click(await screen.findByRole("button", { name: /Alpha topic/ }))
    await waitFor(() => expect(useActiveSessions.getState().activeSessions.A).toBe(SESSION_ID))
    const post = http.requests.find(
      (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/",
    )
    expect(post?.body).toMatchObject({ topic: "alpha" })
    const msg = http.requests.find(
      (r) => r.path === `/api/v1/agent/sessions/${SESSION_ID}/messages`,
    )
    expect(msg?.body).toMatchObject({ content: "" })
  })

  it("re-enables the tiles after a successful start", async () => {
    setup()
    await userEvent.click(await screen.findByRole("button", { name: /Alpha topic/ }))
    await waitFor(() => expect(useActiveSessions.getState().activeSessions.A).toBe(SESSION_ID))
    await waitFor(() => expect(screen.getByRole("button", { name: /Alpha topic/ })).toBeEnabled())
  })

  it("leaves the tiles inert for a viewer", async () => {
    setup("viewer")
    expect(await screen.findByRole("button", { name: /Alpha topic/ })).toBeDisabled()
  })

  it.each([
    ["no working model", { agent: "unconfigured" as const }],
    ["no pixi", { pixi_available: false }],
  ])("locks the tiles with %s, so no session starts", async (_, version) => {
    setup("owner", true, version)
    const tile = await screen.findByRole("button", { name: /Alpha topic/ })
    await waitFor(() => expect(tile).toBeDisabled())
    await userEvent.click(tile)
    expect(http.requests.some((r) => r.method === "POST")).toBe(false)
  })

  it("has no starters section without topics", async () => {
    setup("owner", false)
    await screen.findByRole("heading", { name: "Alpha" })
    expect(screen.queryByRole("group", { name: "Study topics" })).not.toBeInTheDocument()
  })

  it("is hidden once a tab is open", async () => {
    setup()
    await screen.findByRole("heading", { name: "Alpha" })
    act(() => {
      useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "A" })
    })
    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Alpha" })).not.toBeInTheDocument(),
    )
  })
})
