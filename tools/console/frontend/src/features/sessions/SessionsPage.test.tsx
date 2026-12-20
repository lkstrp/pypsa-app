/** A seam test for the Sessions page over the query harness. */
import { Route, Routes, useLocation, useParams } from "react-router"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import {
  PERSONA,
  SESSION_ROW,
  stubFetch,
  testQueryClient,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import type { SessionOpener } from "@/lib/api/queries"
import { SessionsPage } from "./SessionsPage"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

/** Renders the page at `/`, with a route probe at `/sessions/:sessionId` that
 * surfaces the id and the router state a create navigates with. */
function SessionProbe() {
  const { sessionId } = useParams<{ sessionId: string }>()
  const location = useLocation()
  const opener = (location.state as { opener?: SessionOpener } | null)?.opener
  return <div data-testid="session-probe">{`${sessionId ?? ""}:${opener ? JSON.stringify(opener) : "none"}`}</div>
}

function Location() {
  const { search } = useLocation()
  return <div data-testid="search">{search}</div>
}

function renderPage(path = "/") {
  const Wrapper = wrapper(testQueryClient(), [path])
  render(
    <Wrapper>
      <Location />
      <Routes>
        <Route path="/" element={<SessionsPage />} />
        <Route path="/sessions" element={<SessionsPage />} />
        <Route path="/sessions/:sessionId" element={<SessionProbe />} />
      </Routes>
    </Wrapper>,
  )
}

describe("SessionsPage", () => {
  it("renders the record columns from /api/sessions", async () => {
    http.route("/api/sessions", [
      {
        ...SESSION_ROW,
        user_hash: "0123456789abcdef",
        signals: [{ kind: "rephrase", count: 2 }],
        turns: 7,
      },
      {
        ...SESSION_ROW,
        id: "abcdef1234567890",
        name: null,
        source: "eval",
        stage: "results",
        outcome: { kind: "errored", label: "Errored" },
      },
    ])

    renderPage()

    expect(await screen.findByText("session one")).toBeInTheDocument()
    expect(screen.getByText("abcdef12")).toBeInTheDocument()
    expect(screen.getByText("01234567")).toHaveAttribute("title", "0123456789abcdef")
    expect(screen.getByText("Finished")).toBeInTheDocument()
    expect(screen.getByText("Errored")).toBeInTheDocument()
    expect(screen.getByText("rephrase 2")).toBeInTheDocument()
    expect(screen.getByRole("img", { name: "Stage reached: results" })).toBeInTheDocument()
    expect(screen.getByText("7")).toBeInTheDocument()
  })

  it("opens a session on row click", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions", [SESSION_ROW])
    renderPage()

    await user.click(await screen.findByText("session one"))

    expect(await screen.findByTestId("session-probe")).toHaveTextContent("s1")
  })

  it("puts a changed filter in the URL and the request", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions", [SESSION_ROW])

    renderPage()
    await screen.findByText("session one")

    await user.click(screen.getByRole("combobox", { name: "Outcome" }))
    await user.click(await screen.findByRole("option", { name: "errored" }))

    await waitFor(() => expect(http.last()?.url).toContain("outcome=errored"))
    expect(screen.getByTestId("search")).toHaveTextContent("?outcome=errored")
  })

  it("pre-selects the filters from the URL and requests them", async () => {
    http.route("/api/sessions", [SESSION_ROW])

    renderPage("/?stage=run&signal=cancel&batch=b1")

    await screen.findByText("session one")
    expect(screen.getByRole("combobox", { name: "Stage" })).toHaveTextContent("run")
    expect(screen.getByRole("combobox", { name: "Signal" })).toHaveTextContent("cancel")
    expect(screen.getByRole("combobox", { name: "Outcome" })).toHaveTextContent("All outcomes")
    const filtered = http.requests.find((r) => r.url.includes("stage=run"))
    expect(filtered?.url).toContain("signal=cancel")
    expect(filtered?.url).toContain("batch=b1")
  })

  it("says the filters match nothing rather than that there are no sessions", async () => {
    http.route("/api/sessions", [])

    renderPage("/?stage=run")

    expect(await screen.findByText("No sessions match these filters.")).toBeInTheDocument()
    expect(screen.queryByText("No sessions yet.")).not.toBeInTheDocument()
  })

  it("shows the review progress in the sub-nav", async () => {
    http.route("/api/sessions", [SESSION_ROW])
    http.route("/api/review", { week: "2026-W50", total: 30, labelled: 4, items: [] })

    renderPage("/sessions")

    expect(await screen.findByRole("link", { name: "Review queue · 4 of 30" })).toBeInTheDocument()
  })

  it("posts project, model and instructions, then navigates with the opener", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions", [])
    http.route("/api/projects", [{ id: "p1", name: "Project One" }])
    http.route("/api/models", {
      agent: "assistant",
      node_models: { bundle_review: "model-a", chat: "model-a", diagnosis: "model-a" },
      agent_models: ["model-a", "model-b"],
    })
    http.route("/api/personas", [PERSONA])

    renderPage()
    await screen.findByText(/no sessions yet/i)

    await user.click(screen.getByRole("button", { name: /new session/i }))
    expect(await screen.findByRole("dialog")).toBeInTheDocument()

    await user.click(screen.getByRole("combobox", { name: "Project" }))
    await user.click(await screen.findByRole("option", { name: "Project One" }))

    await user.click(screen.getByRole("combobox", { name: "Model: chat" }))
    await user.click(await screen.findByRole("option", { name: "model-b" }))

    await user.type(screen.getByLabelText(/instructions/i), "Focus on offshore wind.")

    await user.click(screen.getByRole("tab", { name: /type it/i }))
    await user.type(screen.getByPlaceholderText(/what should the session open with/i), "Let's explore wind capacity.")

    http.reply({ ...SESSION_ROW, id: "new-session-id", name: null, turns: 0 }, 201)
    await user.click(screen.getByRole("button", { name: /start session/i }))

    const probe = await screen.findByTestId("session-probe")
    expect(within(probe).getByText(/new-session-id/)).toBeInTheDocument()
    expect(probe.textContent).toContain(
      JSON.stringify({ kind: "text", text: "Let's explore wind capacity." }),
    )

    const created = http.requests.find((r) => r.method === "POST" && r.path === "/api/sessions")
    expect(created?.body).toEqual({
      project_id: "p1",
      model_overrides: { chat: "model-b" },
      instructions: "Focus on offshore wind.",
    })
  })

  async function startSessionAndPost(pick: (user: ReturnType<typeof userEvent.setup>) => Promise<void>) {
    const user = userEvent.setup()
    http.route("/api/sessions", [])
    http.route("/api/projects", [])
    http.route("/api/models", {
      agent: "assistant",
      node_models: { bundle_review: "model-a", chat: "model-a", diagnosis: "model-a" },
      agent_models: ["model-a", "model-b"],
    })
    http.route("/api/personas", [PERSONA])

    renderPage()
    await screen.findByText(/no sessions yet/i)
    await user.click(screen.getByRole("button", { name: /new session/i }))
    for (const node of ["bundle_review", "chat", "diagnosis"]) {
      expect(await screen.findByRole("combobox", { name: `Model: ${node}` })).toHaveTextContent("model-a")
    }
    await pick(user)
    await user.click(screen.getByRole("tab", { name: /type it/i }))
    await user.type(screen.getByPlaceholderText(/what should the session open with/i), "Hi")
    http.reply({ id: "new-session-id" }, 201)
    await user.click(screen.getByRole("button", { name: /start session/i }))
    await screen.findByTestId("session-probe")
    return http.requests.find((r) => r.method === "POST" && r.path === "/api/sessions")
  }

  it("overriding one node posts only that node", async () => {
    const created = await startSessionAndPost(async (user) => {
      await user.click(screen.getByRole("combobox", { name: "Model: diagnosis" }))
      await user.click(await screen.findByRole("option", { name: "model-b" }))
    })
    expect((created?.body as { model_overrides?: unknown } | undefined)?.model_overrides).toEqual({ diagnosis: "model-b" })
  })

  it("posts no overrides when every node stays at its default", async () => {
    const created = await startSessionAndPost(async () => {})
    expect((created?.body as { model_overrides?: unknown } | undefined)?.model_overrides).toEqual({})
  })

  it("surfaces a lookup failure instead of silently showing empty Selects", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions", [])
    http.route("/api/projects", { detail: "app unreachable" }, 502)
    http.route("/api/models", { agent: "assistant", node_models: { bundle_review: "model-a", chat: "model-a", diagnosis: "model-a" }, agent_models: ["model-a"] })
    http.route("/api/personas", [PERSONA])

    renderPage()
    await screen.findByText(/no sessions yet/i)

    await user.click(screen.getByRole("button", { name: /new session/i }))

    expect(await screen.findByText("app unreachable")).toBeInTheDocument()
  })
})
