/**
 * A seam test for the Session page over the query harness, with routed
 * session, turns, spans, span detail and artifacts bodies, and a fake
 * `EventSource` standing in for the live stream.
 */
import { Route, Routes } from "react-router"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import {
  SESSION_ROW,
  TURN,
  stubEventSource,
  stubFetch,
  refetchAll,
  testQueryClient,
  wrapper,
  type EventSourceStub,
  type FetchStub,
} from "@/test/query-harness"
import type { PromptDiff, PromptDocument, SpanDetail, SpanNode } from "@/lib/api/client"
import { SessionPage } from "./SessionPage"

let http: FetchStub
let sse: EventSourceStub

const TOOL_SPAN: SpanNode = {
  span_id: "sp-tool",
  parent_span_id: "sp-invoke",
  name: "execute_tool add",
  operation: "execute_tool",
  kind: 1,
  status_code: 0,
  start_ns: 410_000_000,
  end_ns: 800_000_000,
  duration_ms: 390,
  model: null,
  tool_name: "add",
  agent_name: null,
  input_tokens: null,
  output_tokens: null,
  children: [],
}

const CHAT_SPAN: SpanNode = {
  span_id: "sp-chat",
  parent_span_id: "sp-invoke",
  name: "chat function:fn:",
  operation: "chat",
  kind: 1,
  status_code: 0,
  start_ns: 20_000_000,
  end_ns: 400_000_000,
  duration_ms: 380,
  model: "gpt-test",
  tool_name: null,
  agent_name: null,
  input_tokens: 100,
  output_tokens: 50,
  children: [],
}

const SPAN_TREE: SpanNode[] = [
  {
    span_id: "sp-turn",
    parent_span_id: null,
    name: "turn",
    operation: null,
    kind: 1,
    status_code: 0,
    start_ns: 0,
    end_ns: 1_000_000_000,
    duration_ms: 1000,
    model: null,
    tool_name: null,
    agent_name: null,
    input_tokens: null,
    output_tokens: null,
    children: [
      {
        span_id: "sp-invoke",
        parent_span_id: "sp-turn",
        name: "invoke_agent agent",
        operation: "invoke_agent",
        kind: 1,
        status_code: 0,
        start_ns: 10_000_000,
        end_ns: 900_000_000,
        duration_ms: 890,
        model: null,
        tool_name: null,
        agent_name: "agent",
        input_tokens: null,
        output_tokens: null,
        children: [CHAT_SPAN, TOOL_SPAN],
      },
    ],
  },
]

const OTHER_TURN_SPAN_TREE: SpanNode[] = [
  {
    span_id: "sp-other-turn",
    parent_span_id: null,
    name: "turn",
    operation: null,
    kind: 1,
    status_code: 0,
    start_ns: 0,
    end_ns: 500_000_000,
    duration_ms: 500,
    model: null,
    tool_name: null,
    agent_name: null,
    input_tokens: null,
    output_tokens: null,
    children: [],
  },
]

const CHAT_SPAN_DETAIL: SpanDetail = {
  ...CHAT_SPAN,
  session_id: "s1",
  message_id: "m1",
  trace_id: "t1",
  status_message: null,
  scope: null,
  attributes: {
    "gen_ai.system_instructions": [{ type: "text", content: "Be terse." }],
    "gen_ai.input.messages": [{ role: "user", parts: [{ type: "text", content: "add 1 and 2" }] }],
    "gen_ai.tool.definitions": [
      { name: "add", description: "Add two numbers", parameters: { type: "object" } },
    ],
    "gen_ai.output.messages": [{ role: "assistant", parts: [{ type: "text", content: "three" }] }],
  },
  resource: {},
}

const PROMPT_DOCUMENT: PromptDocument = {
  session_id: "s1",
  message_id: "m1",
  span_id: "sp-chat",
  model: "gpt-test",
  instructions: "Be terse.",
  tools: ["add"],
  text: "SYSTEM: Be terse.\nUSER: add 1 and 2",
}

const PROMPT_DIFF: PromptDiff = {
  a: PROMPT_DOCUMENT,
  b: { ...PROMPT_DOCUMENT, text: "SYSTEM: Be terse.\nUSER: add 3 and 4" },
  diff: "--- a/prompt\n+++ b/prompt\n@@ -1,2 +1,2 @@\n-old line\n+new line",
}

function routeSession() {
  http.route("/api/sessions", [SESSION_ROW])
  http.route("/api/sessions/s1", SESSION_ROW)
  http.route("/api/sessions/s1/turns", [TURN])
  http.route("/api/sessions/s1/turns/m1/spans", SPAN_TREE)
  http.route("/api/spans/sp-chat", CHAT_SPAN_DETAIL)
  http.route("/api/sessions/s1/artifacts", {
    artifacts: [
      { name: "specs.yaml", content: "the specs body" },
      { name: "bundle.yaml", content: null },
    ],
    snapshots: [
      { stage: "scoping", review_findings: [], dry_run_ok: null, review_current: false },
      {
        stage: "pre-bundle",
        review_findings: ["snapshot: carrier missing"],
        dry_run_ok: false,
        review_current: true,
      },
      { stage: "post-oracle", review_findings: [], dry_run_ok: true, review_current: true },
    ],
  })
}

beforeEach(() => {
  http = stubFetch()
  sse = stubEventSource()
})

function renderPage(client = testQueryClient()) {
  const Wrapper = wrapper(client, ["/sessions/s1"])
  render(
    <Wrapper>
      <Routes>
        <Route path="/sessions/:sessionId" element={<SessionPage />} />
      </Routes>
    </Wrapper>,
  )
}

describe("SessionPage", () => {
  it("lists the turn with its token pill and referee foot", async () => {
    routeSession()

    renderPage()

    expect(await screen.findByText("hello")).toBeInTheDocument()
    expect(screen.getByText("100/50")).toBeInTheDocument()

    expect(screen.getByTitle(/scoping: no review/i)).toBeInTheDocument()
    expect(screen.getByTitle(/pre-bundle: 1 finding/i)).toBeInTheDocument()
  })

  it("shows the trace tree rooted at turn, with the chat span's detail on selection", async () => {
    const user = userEvent.setup()
    routeSession()

    renderPage()

    expect(await screen.findByText("turn")).toBeInTheDocument()
    expect(screen.getByText("invoke_agent agent")).toBeInTheDocument()
    expect(screen.getByText("chat function:fn:")).toBeInTheDocument()
    expect(screen.getByText("execute_tool add")).toBeInTheDocument()

    await user.click(screen.getByText("chat function:fn:"))

    expect(await screen.findByText("Be terse.")).toBeInTheDocument()
    expect(screen.getByText("add")).toBeInTheDocument()
  })

  it("goes live once the EventSource opens and re-fetches turns on a turn span", async () => {
    routeSession()

    renderPage()
    await screen.findByText("hello")

    expect(screen.getByText("connecting")).toBeInTheDocument()

    sse.last()?.emit("open")
    expect(await screen.findByText("live")).toBeInTheDocument()

    const turnsRequestsBefore = http.requests.filter((r) => r.path === "/api/sessions/s1/turns").length
    sse.last()?.emit("span", { name: "turn" })

    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === "/api/sessions/s1/turns").length).toBeGreaterThan(
        turnsRequestsBefore,
      ),
    )
  })

  it("shows the routed chat messages with a tool-call pill", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/messages", [
      {
        id: "msg-1",
        role: "user",
        status: "complete",
        created_at: "2026-01-01T00:00:00Z",
        parts: { version: 1, parts: [{ type: "text", text: "what's the wind capacity?" }] },
      },
      {
        id: "msg-2",
        role: "assistant",
        status: "complete",
        created_at: "2026-01-01T00:00:05Z",
        parts: {
          version: 1,
          parts: [
            { type: "text", text: "Let me check that." },
            { type: "tool-call", id: "tc-1", name: "query_table", args: {}, summary: "done" },
          ],
        },
      },
    ])

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Chat" }))

    expect(await screen.findByText("what's the wind capacity?")).toBeInTheDocument()
    expect(screen.getByText("Let me check that.")).toBeInTheDocument()
    expect(screen.getByText("query_table")).toBeInTheDocument()
  })

  it("labels chart, chart-ref, ask and answer parts as pills", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/messages", [
      {
        id: "msg-1",
        role: "assistant",
        status: "complete",
        created_at: "2026-01-01T00:00:00Z",
        parts: {
          version: 1,
          parts: [
            { type: "chart", project_id: "p1", definition: { source: "dispatch" }, title: "Dispatch", directive: "" },
            {
              type: "chart-ref",
              project_id: "p1",
              scope_kind: "network",
              scope_id: "n.nc",
              entry_id: "e1",
              title: "Prices",
              gist: null,
            },
            { type: "ask", questions: [{ id: "q1", kind: "text", prompt: "Which year?" }] },
          ],
        },
      },
      {
        id: "msg-2",
        role: "user",
        status: "complete",
        created_at: "2026-01-01T00:00:09Z",
        parts: { version: 1, parts: [{ type: "answer", question_id: "q1", key: "year", values: ["2030"] }] },
      },
    ])

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Chat" }))

    expect(await screen.findByText("chart: Dispatch")).toBeInTheDocument()
    expect(screen.getByText("chart-ref: Prices")).toBeInTheDocument()
    expect(screen.getByText("ask: 1 question")).toBeInTheDocument()
    expect(screen.getByText("answer: year = 2030")).toBeInTheDocument()
  })

  it("renders the selected turn's prompt document text", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", PROMPT_DOCUMENT)

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    expect(await screen.findByText(/add 1 and 2/)).toBeInTheDocument()
  })

  it("shows a unified diff once a turn is picked in the diff picker", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", PROMPT_DOCUMENT)
    http.route("/api/prompt-diff", PROMPT_DIFF)

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Prompt" }))
    await screen.findByText(/add 1 and 2/)

    await user.click(screen.getByRole("button", { name: /diff against/i }))
    await user.click(screen.getByRole("combobox", { name: "Turn" }))
    await user.click(await screen.findByRole("option", { name: /hello/i }))
    await user.click(screen.getByRole("button", { name: "Diff" }))

    expect(await screen.findByText("+new line")).toBeInTheDocument()
  })

  it("shows artifact content and the bundle review findings", async () => {
    const user = userEvent.setup()
    routeSession()

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Artifacts" }))

    expect(await screen.findByText("the specs body")).toBeInTheDocument()
    expect(screen.getByText("snapshot: carrier missing")).toBeInTheDocument()
  })

  it("shows an error notice instead of hanging on Loading artifacts… when the request fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/artifacts", { detail: "app unreachable" }, 502)

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Artifacts" }))

    expect(await screen.findByText("app unreachable")).toBeInTheDocument()
    expect(screen.queryByText(/loading artifacts/i)).not.toBeInTheDocument()
  })

  it("shows an error notice instead of hanging on Loading prompt… for a non-409 failure", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", { detail: "unknown turn" }, 404)

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    const notice = await screen.findByText("unknown turn")
    expect(notice).toHaveClass("text-destructive")
    expect(screen.queryByText(/loading prompt/i)).not.toBeInTheDocument()
  })

  it("keeps the muted 409 wording for a turn with no model request yet", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", { detail: "turn has no model request yet" }, 409)

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    const notice = await screen.findByText("turn has no model request yet")
    expect(notice).toHaveClass("text-muted-foreground")
  })

  it("clears the selected span when a live update moves the effective turn", async () => {
    const user = userEvent.setup()
    routeSession()

    renderPage()
    await screen.findByText("hello")

    await user.click(await screen.findByText("chat function:fn:"))
    expect(await screen.findByText("Be terse.")).toBeInTheDocument()

    const secondTurn = { ...TURN, message_id: "m2", user_text: "another question" }
    http.route("/api/sessions/s1/turns", [TURN, secondTurn])
    http.route("/api/sessions/s1/turns/m2/spans", OTHER_TURN_SPAN_TREE)

    sse.last()?.emit("span", { name: "turn" })

    // Confirms the turns list actually refetched to the live-appended second
    // turn before checking the span selection followed it - `turn`'s node
    // name alone would pass trivially against the stale tree too.
    await screen.findByText("another question")
    expect(await screen.findByText("Select a span to see its detail.")).toBeInTheDocument()
    expect(screen.queryByText("Be terse.")).not.toBeInTheDocument()
  })

  it("lists a routed run with its status", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/runs", [
      { run_id: "r1", name: "validation run", message_id: "m1", status: "RUNNING" },
    ])
    http.route("/api/sessions/s1/figures", [])

    renderPage()
    await screen.findByText("hello")

    await user.click(screen.getByRole("tab", { name: /runs/i }))

    expect(await screen.findByText("validation run")).toBeInTheDocument()
    expect(screen.getByText("Running")).toBeInTheDocument()
  })

  it("keeps the loaded view when a live refetch of turns or session fails", async () => {
    routeSession()
    renderPage()
    await screen.findByText("hello")
    sse.last()?.emit("open")
    http.route("/api/sessions/s1/turns", { detail: "turns unavailable" }, 500)
    http.route("/api/sessions/s1", { detail: "session unavailable" }, 500)
    const before = http.requests.length
    sse.last()?.emit("span", { name: "turn" })
    await waitFor(() => {
      const after = http.requests.slice(before).map((r) => r.path)
      expect(after).toContain("/api/sessions/s1/turns")
      expect(after).toContain("/api/sessions/s1")
    })
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(screen.queryByText(/unavailable/)).not.toBeInTheDocument()
    expect(screen.getByText("hello")).toBeInTheDocument()
  })

  it.each([
    ["Chat", "/api/sessions/s1/messages", "a kept message"],
    ["Artifacts", "/api/sessions/s1/artifacts", "the specs body"],
    ["Runs", "/api/sessions/s1/runs", "validation run"],
    ["Runs", "/api/sessions/s1/figures", "validation run"],
  ])("keeps the loaded %s tab when a refetch of %s fails", async (tab, path, text) => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/messages", [
      {
        id: "msg-1",
        role: "user",
        status: "complete",
        created_at: "2026-01-01T00:00:00Z",
        parts: { version: 1, parts: [{ type: "text", text: "a kept message" }] },
      },
    ])
    http.route("/api/sessions/s1/runs", [
      { run_id: "r1", name: "validation run", message_id: "m1", status: "RUNNING" },
    ])
    http.route("/api/sessions/s1/figures", [])
    const client = testQueryClient()
    renderPage(client)
    await screen.findByText("hello")
    await user.click(screen.getByRole("tab", { name: new RegExp(`^${tab}`, "i") }))
    expect(await screen.findByText(text)).toBeInTheDocument()

    http.route(path, { detail: "tab unavailable" }, 500)
    await refetchAll(client)

    expect(screen.queryByText("tab unavailable")).not.toBeInTheDocument()
    expect(screen.getByText(text)).toBeInTheDocument()
  })

  it("shows an ErrorState with Retry when the turns query fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns", { detail: "turns unavailable" }, 500)

    renderPage()

    expect(await screen.findByText("turns unavailable")).toBeInTheDocument()
    http.route("/api/sessions/s1/turns", [TURN])
    await user.click(screen.getByRole("button", { name: "Retry" }))
    expect(await screen.findByText("hello")).toBeInTheDocument()
  })

  it("shows an ErrorState when the chat messages query fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/messages", { detail: "chat unavailable" }, 500)

    renderPage()
    await screen.findByText("hello")
    await user.click(screen.getByRole("tab", { name: "Chat" }))

    expect(await screen.findByText("chat unavailable")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
  })

  it("shows an ErrorState when the spans query fails", async () => {
    routeSession()
    http.route("/api/sessions/s1/turns/m1/spans", { detail: "spans unavailable" }, 500)

    renderPage()

    expect(await screen.findByText("spans unavailable")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
  })

  it("shows an ErrorState when the runs query fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/runs", { detail: "runs unavailable" }, 500)
    http.route("/api/sessions/s1/figures", [])

    renderPage()
    await screen.findByText("hello")
    await user.click(screen.getByRole("tab", { name: /runs/i }))

    expect(await screen.findByText("runs unavailable")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
  })

  it("shows an ErrorState when the figures query fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/runs", [])
    http.route("/api/sessions/s1/figures", { detail: "figures unavailable" }, 500)

    renderPage()
    await screen.findByText("hello")
    await user.click(screen.getByRole("tab", { name: /runs/i }))

    expect(await screen.findByText("figures unavailable")).toBeInTheDocument()
  })
})
