/** The hook behind every new-chat surface: project and session creation and retry. */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import {
  ME,
  PROJECT as PROJECT_FIXTURE,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { agentKeys, projectFilterQ } from "@/lib/api/queries"
import type { AgentSessionView } from "@/lib/api/types"
import { useLayoutStore } from "@/workspace"
import { TURNS_KEY } from "@/workspace/assistant-layout/controller"
import { useActiveSessions } from "./sessions"
import { peekChatDraft, sessionDraftKey } from "./drafts"
import { useStartChat } from "./start-chat"

const SESSIONS_PATH = "/api/v1/agent/sessions/"
const view = {
  id: "s9",
  name: "New session",
  node_models: {},
  project_id: "p1",
  created_at: "2026-08-17T09:00:00Z",
  updated_at: "2026-08-17T09:00:00Z",
  seq: "0",
  cost: { amount: 0, currency: "EUR", unpriced: [] },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route(SESSIONS_PATH, view, 200)
  http.route("/api/v1/agent/sessions/s9/messages", { message_id: "m9" }, 200)
  http.route("/api/v1/projects/", { ...PROJECT_FIXTURE, id: "p9" }, 200)
  useActiveSessions.setState({ activeSessions: {} })
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
})

const mount = (projectId?: string) => {
  const probe = {
    current: undefined as unknown as ReturnType<typeof useStartChat>,
  }
  const Probe = () => {
    probe.current = useStartChat(projectId)
    return null
  }
  const { client } = renderApp(<Probe />, {
    stub: http,
    auth: { version: {}, me: ME },
  })
  return Object.assign(probe, { client })
}

const creates = () => http.requests.filter((r) => r.method === "POST" && r.path === SESSIONS_PATH)
const projectCreates = () =>
  http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/")

describe("useStartChat", () => {
  it("creates the session in the given project", async () => {
    const probe = mount("p1")
    let landed: string | undefined
    await act(async () => {
      landed = await probe.current.start({ content: "hi" })
    })
    expect(landed).toBe("p1")
    expect(creates().map((r) => r.body)).toEqual([{ project_id: "p1" }])
    expect(useActiveSessions.getState().activeSessions.p1).toBe("s9")
    expect(probe.current.sending).toBe(false)
  })

  it("brings the assistant forward on mobile once the chat starts", async () => {
    const probe = mount("p1")
    expect(useLayoutStore.getState().frame.mobileView).toBe("editor")
    await act(async () => {
      await probe.current.start({ content: "hi" })
    })
    expect(useLayoutStore.getState().frame.mobileView).toBe("chat")
  })

  it("creates the project when none is given and returns its id", async () => {
    const probe = mount()
    let landed: string | undefined
    await act(async () => {
      landed = await probe.current.start({ content: "hi" })
    })
    expect(landed).toBe("p9")
    expect(projectCreates().map((r) => r.body)).toEqual([{}])
    expect(creates().map((r) => r.body)).toEqual([{ project_id: "p9" }])
  })

  it("seeds the new project's contents and networks as empty so it mounts chat-only", async () => {
    const probe = mount()
    // The test client drops unobserved data at once, the app's client keeps it for minutes.
    probe.client.setQueryDefaults(["project", "p9"], { gcTime: Infinity })
    probe.client.setQueryDefaults(["project-networks", "p9"], {
      gcTime: Infinity,
    })
    await act(async () => {
      await probe.current.start({ content: "hi" })
    })
    expect(probe.client.getQueryData(["project", "p9", "contents"])).toEqual({
      reports: [],
      runs: [],
      sessions: [],
      other_session_count: 0,
    })
    expect(probe.client.getQueryData(["project-networks", "p9"])).toEqual({
      data: [],
    })
  })

  it("seeds the session list and view with the user's message so the chat opens in one frame", async () => {
    http.route("/api/v1/agent/sessions/s9/messages", { message_id: "m9" }, 200)
    const probe = mount()
    probe.client.setQueryDefaults(["agent-sessions"], { gcTime: Infinity })
    probe.client.setQueryDefaults(["agent-session"], { gcTime: Infinity })
    await act(async () => {
      await probe.current.start({ content: "hi" })
    })
    const list = probe.client.getQueryData<{ id: string }[]>(
      agentKeys.sessionList(projectFilterQ("p9")),
    )
    expect(list?.map((s) => s.id)).toEqual(["s9"])
    const cached = probe.client.getQueryData<AgentSessionView>(agentKeys.session("s9"))
    expect(cached?.id).toBe("s9")
    expect(cached?.messages).toMatchObject([
      {
        id: "m9",
        role: "user",
        status: "complete",
        active: false,
        parts: { parts: [{ type: "text", text: "hi" }] },
        parts_seq: "0",
      },
    ])
  })

  it("seeds the view with no messages when the send fails", async () => {
    http.route("/api/v1/agent/sessions/s9/messages", { detail: "busy" }, 409)
    const probe = mount()
    probe.client.setQueryDefaults(["agent-session"], { gcTime: Infinity })
    await act(async () => {
      await probe.current.start({ content: "hi" })
    })
    const cached = probe.client.getQueryData<AgentSessionView>(agentKeys.session("s9"))
    expect(cached?.id).toBe("s9")
    expect(cached?.messages).toEqual([])
  })

  it("leaves an existing project's caches alone", async () => {
    const probe = mount("p1")
    probe.client.setQueryDefaults(["project", "p1"], { gcTime: Infinity })
    await act(async () => {
      await probe.current.start({ content: "hi" })
    })
    expect(probe.client.getQueryData(["project", "p1", "contents"])).toBeUndefined()
  })

  it("reuses the project it made when the session create fails and is retried", async () => {
    http.route(SESSIONS_PATH, { detail: "boom" }, 500)
    const probe = mount()
    let first: string | undefined = "unset"
    await act(async () => {
      first = await probe.current.start({ content: "hi" })
    })
    expect(first).toBeUndefined()
    await waitFor(() => expect(probe.current.sending).toBe(false))

    http.route(SESSIONS_PATH, view, 200)
    let second: string | undefined
    await act(async () => {
      second = await probe.current.start({ content: "hi" })
    })
    expect(second).toBe("p9")
    expect(projectCreates()).toHaveLength(1)
  })

  it("makes a new project once a chat was started inside the one a failed Start left", async () => {
    http.route(SESSIONS_PATH, { detail: "boom" }, 500)
    const start = mount()
    await act(async () => {
      await start.current.start({ content: "hi" })
    })
    http.route(SESSIONS_PATH, view, 200)
    const inProject = mount("p9")
    await act(async () => {
      await inProject.current.start({ content: "hi" })
    })
    await act(async () => {
      await start.current.start({ content: "other" })
    })
    expect(projectCreates()).toHaveLength(2)
  })

  it("stashes the draft on a failed post and still lands the session", async () => {
    http.route("/api/v1/agent/sessions/s9/messages", { detail: "boom" }, 500)
    const probe = mount("p1")
    let landed: string | undefined
    await act(async () => {
      landed = await probe.current.start({ content: "Lost text" })
    })
    expect(landed).toBe("p1")
    expect(peekChatDraft(sessionDraftKey("s9"))).toBe("Lost text")
  })

  it("marks the session watched before the message post resolves", async () => {
    let watchedAtPost: string | null = null
    http.route(
      "/api/v1/agent/sessions/s9/messages",
      () => {
        watchedAtPost = localStorage.getItem(TURNS_KEY)
        return { message_id: "m9" }
      },
      200,
    )
    const probe = mount("p1")
    await act(async () => {
      await probe.current.start({ content: "Hi" })
    })
    expect(JSON.parse(watchedAtPost ?? "null")).toEqual({ s9: {} })
  })
})
