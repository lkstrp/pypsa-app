/** A seam test for the Session page over the query harness with a fake `EventSource`. */
import { Route, Routes } from "react-router"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import {
  CONVERSATION,
  CONVERSATION_TURN,
  SESSION_DETAIL,
  stubEventSource,
  stubFetch,
  refetchAll,
  testQueryClient,
  wrapper,
  type EventSourceStub,
  type FetchStub,
} from "@/test/query-harness"
import type { PromptDiff, PromptDocument, SpanDetail, SpanNode } from "@/lib/api/client"
import type { Conversation, ConversationTurn } from "@/lib/api/queries"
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

function routeSession(conversation: Conversation = CONVERSATION, detail = SESSION_DETAIL) {
  http.route("/api/sessions", [SESSION_DETAIL.row])
  http.route("/api/sessions/s1", detail)
  http.route("/api/sessions/s1/conversation", conversation)
  http.route("/api/sessions/s1/turns/m1/spans", SPAN_TREE)
  http.route("/api/spans/sp-chat", CHAT_SPAN_DETAIL)
  http.route("/api/sessions/s1/artifacts", { bundle: "scenarios: [with_plant]" })
  http.route("/api/sessions/s1/toolsets", [])
  http.route("/api/failure-modes", ["tool loop", "chart missing"])
}

function withItems(items: ConversationTurn["items"], level: Conversation["level"] = "content"): Conversation {
  return { ...CONVERSATION, level, turns: [{ ...CONVERSATION_TURN, items }] }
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

/** Resolves once the timeline lists the first turn. */
const loaded = () => screen.findByRole("button", { name: /#1/ })

describe("SessionPage", () => {
  it("shows source, outcome and model in the header and lists the turn in the timeline", async () => {
    routeSession({
      ...CONVERSATION,
      turns: [{ ...CONVERSATION_TURN, tool_calls: 3, failed: true }],
    })

    renderPage()

    const turn = await loaded()
    expect(turn).toHaveTextContent("1.2 s")
    expect(turn).toHaveTextContent("3 tools")
    expect(screen.getByLabelText("turn failed")).toBeInTheDocument()
    expect(screen.getByText("app")).toBeInTheDocument()
    expect(screen.getAllByText("Finished").length).toBeGreaterThan(0)
    expect(screen.getAllByText("gpt-test").length).toBeGreaterThan(0)
  })

  it("renders the conversation text in order", async () => {
    routeSession(
      withItems([
        { type: "user_text", text: "first question" },
        { type: "assistant_text", text: "an answer" },
        { type: "user_text", text: "second question" },
      ]),
    )

    renderPage()
    await screen.findByText("an answer")

    const texts = ["first question", "an answer", "second question"].map((t) => screen.getAllByText(t).at(-1) as HTMLElement)
    texts.slice(1).forEach((node, i) => {
      expect(texts[i].compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })
  })

  it("renders markdown without raw HTML, so a script in model text stays text", async () => {
    routeSession(
      withItems([
        {
          type: "assistant_text",
          text: "## Result\n\nA **bold** claim with `code` and [a link](https://example.com) <script>alert(1)</script>\n\n- one\n- two\n\n[bad](javascript:alert(1))",
        },
      ]),
    )

    renderPage()

    expect(await screen.findByRole("heading", { name: "Result" })).toBeInTheDocument()
    expect(screen.getByText("bold").tagName).toBe("STRONG")
    expect(screen.getByText("code").tagName).toBe("CODE")
    expect(screen.getByRole("link", { name: "a link" })).toHaveAttribute("href", "https://example.com")
    expect(screen.getAllByRole("listitem")).toHaveLength(2)
    expect(screen.getByText(/<script>alert\(1\)<\/script>/)).toBeInTheDocument()
    expect(document.querySelector("script")).toBeNull()
    expect(screen.queryByRole("link", { name: "bad" })).not.toBeInTheDocument()
    expect(screen.getByText(/\[bad\]\(javascript:alert\(1\)\)/)).toBeInTheDocument()
  })

  it("collapses a tool call and shows its arguments once expanded", async () => {
    const user = userEvent.setup()
    routeSession(
      withItems([
        {
          type: "tool_call",
          call_id: "c1",
          span_id: "sp-tool",
          name: "edit_bundle",
          arguments: { path: "bundle.yaml" },
          result: "ok",
          duration_ms: 1200,
          failed: false,
          retry: false,
        },
      ]),
    )

    renderPage()
    const call = await screen.findByRole("button", { name: /edit_bundle/ })
    expect(call).toHaveAttribute("aria-expanded", "false")
    expect(call).toHaveTextContent("1.2 s")
    expect(screen.queryByText(/bundle\.yaml/)).not.toBeInTheDocument()

    await user.click(call)

    expect(call).toHaveAttribute("aria-expanded", "true")
    expect(screen.getByText(/"path": "bundle.yaml"/)).toBeInTheDocument()
    expect(screen.getByText("ok")).toBeInTheDocument()
  })

  it("shows a tool group with its count", async () => {
    routeSession(
      withItems([
        {
          type: "tool_group",
          name: "search_cards",
          count: 3,
          total_ms: 900,
          errors: 1,
          calls: [],
        },
      ]),
    )

    renderPage()

    const group = await screen.findByRole("button", { name: /search_cards/ })
    expect(group).toHaveTextContent("×3")
    expect(group).toHaveTextContent("1 failed")
  })

  it("renders the ask card with the default, details, the chosen answer highlighted, the other text and the unanswered mark", async () => {
    routeSession(
      withItems([
        {
          type: "ask_card",
          call_id: "a1",
          questions: [
            {
              id: "q1",
              key: "horizon",
              prompt: "Which year?",
              options: [
                { value: "2030", label: "2030" },
                { value: "2050", label: "2050", detail: "Slower to solve" },
              ],
              default: "2030",
              answer: { values: ["2050"], other_text: "or maybe later", unanswered: false },
            },
            { id: "q2", key: "scope", prompt: "Which scope?", options: [{ value: "gb", label: "GB" }], answer: { values: [], unanswered: true } },
          ],
        },
      ]),
    )

    renderPage()

    expect(await screen.findByText("Which year?")).toBeInTheDocument()
    expect(screen.getByText("2050")).toHaveAttribute("data-chosen")
    expect(screen.getByText("2030")).not.toHaveAttribute("data-chosen")
    expect(screen.getByText("2030").parentElement).toHaveTextContent("2030default")
    expect(screen.getByText("Slower to solve")).toBeInTheDocument()
    expect(screen.getByText("or maybe later")).toBeInTheDocument()
    expect(screen.getByText("unanswered")).toBeInTheDocument()
  })

  it("renders every sample row of a chart card and how many the chart drew", async () => {
    const rows = Array.from({ length: 10 }, (_, i) => [`gen${i}`, i])
    routeSession(
      withItems([
        { type: "chart_card", title: "Capacity", form: "bar", columns: ["carrier", "value"], rows, total: 12 },
      ]),
    )

    renderPage()

    expect(await screen.findByText("gen9")).toBeInTheDocument()
    expect(screen.getByText("gen0")).toBeInTheDocument()
    expect(screen.getByText("carrier")).toBeInTheDocument()
    expect(screen.getByText("10 of 12 rows")).toBeInTheDocument()
  })

  it("renders an event as an event", async () => {
    routeSession(withItems([{ type: "event", text: "run finished" }]))

    renderPage()

    // The timeline previews the same text, so the conversation's copy is the last.
    expect((await screen.findAllByText("run finished")).length).toBeGreaterThan(1)
    expect(screen.getByText("event")).toBeInTheDocument()
  })

  it("names the metadata level above the conversation", async () => {
    routeSession(withItems([{ type: "user_text", text: null }], "metadata"))

    renderPage()

    expect(await screen.findByRole("note")).toHaveTextContent(/metadata level/i)
    expect(screen.getByText("text not recorded")).toBeInTheDocument()
  })

  it("shows no metadata note at content level", async () => {
    routeSession()
    renderPage()
    await screen.findByText("hi there")
    expect(screen.queryByRole("note")).not.toBeInTheDocument()
  })

  it("renders the composer only when the viewer can act", async () => {
    routeSession(CONVERSATION, { ...SESSION_DETAIL, can_act: false })
    http.route("/api/personas", [])

    renderPage()
    await loaded()

    expect(screen.queryByRole("button", { name: /send as user/i })).not.toBeInTheDocument()
  })

  it("renders the composer when the viewer can act", async () => {
    routeSession()
    http.route("/api/personas", [])

    renderPage()

    expect(await screen.findByRole("button", { name: /send as user/i })).toBeInTheDocument()
  })

  it("renders the composer for a new session whose conversation is not there yet", async () => {
    routeSession()
    http.route("/api/sessions/s1/conversation", { detail: "unknown session" }, 404)
    http.route("/api/personas", [])

    renderPage()

    expect(await screen.findByRole("button", { name: /send as user/i })).toBeInTheDocument()
    expect(screen.queryByText("unknown session")).not.toBeInTheDocument()
  })

  it("saves the label through PUT when the session is in the queue", async () => {
    const user = userEvent.setup()
    routeSession(CONVERSATION, { ...SESSION_DETAIL, in_queue: true })
    http.route("/api/personas", [])
    http.route("/api/sessions/s1/label", {
      outcome: "finished",
      outcome_confirmed: true,
      failure_modes: ["tool loop"],
      note: "looked fine",
      labelled_at: "2026-01-01T00:00:00Z",
    })

    renderPage()

    await user.click(await screen.findByRole("button", { name: "tool loop" }))
    await user.type(screen.getByRole("textbox", { name: "Note" }), "looked fine")
    // The refetch after the save carries the label the server just stamped.
    http.route("/api/sessions/s1", {
      ...SESSION_DETAIL,
      in_queue: true,
      label: {
        outcome: "finished",
        outcome_confirmed: true,
        failure_modes: ["tool loop"],
        note: "looked fine",
        labelled_at: "2026-01-01T00:00:00Z",
      },
    })
    await user.click(screen.getByRole("button", { name: "Save label" }))

    await waitFor(() => {
      const put = http.requests.find((r) => r.method === "PUT" && r.path === "/api/sessions/s1/label")
      expect(put?.body).toEqual({
        outcome: "finished",
        outcome_confirmed: true,
        failure_modes: ["tool loop"],
        note: "looked fine",
      })
    })
    await waitFor(() => expect(http.requests.filter((r) => r.path === "/api/sessions/s1")).toHaveLength(2))
    expect(await screen.findByText("Saved")).toBeInTheDocument()
  })

  it("adds a new failure mode from the label form", async () => {
    const user = userEvent.setup()
    routeSession(CONVERSATION, { ...SESSION_DETAIL, in_queue: true })
    http.route("/api/failure-modes", [])
    http.route("/api/personas", [])
    http.route("/api/sessions/s1/label", {
      outcome: "finished",
      outcome_confirmed: true,
      failure_modes: ["wrong year"],
      note: "",
      labelled_at: "2026-01-01T00:00:00Z",
    })

    renderPage()

    await user.type(await screen.findByRole("textbox", { name: "New failure mode" }), "wrong year{Enter}")
    expect(screen.getByRole("button", { name: "wrong year" })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("textbox", { name: "New failure mode" })).toHaveValue("")
    await user.click(screen.getByRole("button", { name: "Save label" }))

    await waitFor(() => {
      const put = http.requests.find((r) => r.method === "PUT" && r.path === "/api/sessions/s1/label")
      expect(put?.body).toMatchObject({ failure_modes: ["wrong year"] })
    })
  })

  it("never saves a corrected outcome as confirmed", async () => {
    const user = userEvent.setup()
    const label = {
      outcome: "abandoned",
      outcome_confirmed: true,
      failure_modes: [],
      note: "",
      labelled_at: "2026-01-01T00:00:00Z",
    }
    routeSession(CONVERSATION, { ...SESSION_DETAIL, in_queue: true, label })
    http.route("/api/personas", [])
    http.route("/api/sessions/s1/label", label)

    renderPage()

    await screen.findByRole("button", { name: "Save label" })
    const box = screen.getByText("Outcome confirmed").querySelector('[role="checkbox"]')
    expect(box).toHaveAttribute("aria-checked", "false")
    expect(box).toHaveAttribute("aria-disabled", "true")
    await user.click(screen.getByRole("button", { name: "Save label" }))

    await waitFor(() => {
      const put = http.requests.find((r) => r.method === "PUT" && r.path === "/api/sessions/s1/label")
      expect(put?.body).toMatchObject({ outcome: "abandoned", outcome_confirmed: false })
    })
  })

  it("starts the label form empty when the outcome is not one it offers", async () => {
    routeSession(CONVERSATION, {
      ...SESSION_DETAIL,
      in_queue: true,
      row: { ...SESSION_DETAIL.row, outcome: { kind: "active", label: "Active" } },
    })
    http.route("/api/personas", [])

    renderPage()

    expect(await screen.findByRole("button", { name: "Save label" })).toBeDisabled()
  })

  it("lists an eval trial's expectation results in the record panel", async () => {
    routeSession(CONVERSATION, {
      ...SESSION_DETAIL,
      record: {
        ...SESSION_DETAIL.record,
        eval: {
          batch: "batch-a",
          interview: "batch-a-de",
          case: "de",
          passed: false,
          expectations: [
            { name: "stage", expected: "run", observed: "scoping", result: "fail" },
            { name: "report", expected: "yes", observed: "yes", result: "pass" },
          ],
        },
      },
    })
    http.route("/api/personas", [])

    renderPage()
    const panel = await screen.findByRole("complementary", { name: "Record" })

    expect(panel).toHaveTextContent("stage fail: expected run, observed scoping")
    expect(panel).toHaveTextContent("report pass: expected yes, observed yes")
  })

  it("lists model calls, tile, answers, regenerates and reports in the record panel", async () => {
    routeSession(CONVERSATION, {
      ...SESSION_DETAIL,
      record: {
        ...SESSION_DETAIL.record,
        model_calls: 7,
        tile: "capacity",
        answers: [{ key: "horizon", values: ["2030", "2040"], other: "2050 too" }],
        regenerates: 2,
        reports: ["r-1", "r-2"],
      },
    })
    http.route("/api/personas", [])

    renderPage()
    const panel = await screen.findByRole("complementary", { name: "Record" })

    expect(panel).toHaveTextContent("7 model calls")
    expect(panel).toHaveTextContent("capacity")
    expect(panel).toHaveTextContent("horizon: 2030, 2040, 2050 too")
    expect(panel).toHaveTextContent("regenerates2")
    expect(panel).toHaveTextContent("r-1, r-2")
  })

  it("hides the label form when the session is not in the queue and links the case draft", async () => {
    routeSession()
    http.route("/api/personas", [])

    renderPage()
    await loaded()

    expect(screen.queryByRole("button", { name: "Save label" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: /export as case draft/i })).toHaveAttribute(
      "href",
      "/api/sessions/s1/persona-draft",
    )
  })

  it("shows the trace tree rooted at turn, with the chat span's detail on selection", async () => {
    const user = userEvent.setup()
    routeSession()

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: "Trace" }))

    expect(await screen.findByText("turn")).toBeInTheDocument()
    expect(screen.getByText("invoke_agent agent")).toBeInTheDocument()
    expect(screen.getByText("chat function:fn:")).toBeInTheDocument()
    expect(screen.getByText("execute_tool add")).toBeInTheDocument()

    await user.click(screen.getByText("chat function:fn:"))

    expect(await screen.findByText("Be terse.")).toBeInTheDocument()
    expect(screen.getByText("add")).toBeInTheDocument()
  })

  it("scrolls the conversation to the turn clicked in the timeline", async () => {
    const user = userEvent.setup()
    const scrolled: string[] = []
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.getAttribute("data-turn-index") ?? "")
    }
    routeSession({
      ...CONVERSATION,
      turns: [
        CONVERSATION_TURN,
        { ...CONVERSATION_TURN, index: 1, message_id: "m2", items: [{ type: "user_text", text: "another question" }] },
      ],
    })

    renderPage()
    await screen.findByText("hi there")
    await user.click(screen.getByRole("button", { name: /#1/ }))
    await waitFor(() => expect(scrolled).toContain("0"))
    await user.click(screen.getByRole("button", { name: /#2/ }))
    await waitFor(() => expect(scrolled).toContain("1"))
  })

  it("goes live once the EventSource opens and re-fetches the detail and conversation on a turn span", async () => {
    routeSession()

    renderPage()
    await loaded()

    expect(screen.getByText("connecting")).toBeInTheDocument()

    sse.last()?.emit("open")
    expect(await screen.findByText("live")).toBeInTheDocument()

    const count = (path: string) => http.requests.filter((r) => r.path === path).length
    const before = { conversation: count("/api/sessions/s1/conversation"), detail: count("/api/sessions/s1") }
    sse.last()?.emit("span", { name: "turn" })

    await waitFor(() => {
      expect(count("/api/sessions/s1/conversation")).toBeGreaterThan(before.conversation)
      expect(count("/api/sessions/s1")).toBeGreaterThan(before.detail)
    })
  })

  it("renders the selected turn's prompt document text", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", PROMPT_DOCUMENT)

    renderPage()
    await loaded()

    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    expect(await screen.findByText(/add 1 and 2/)).toBeInTheDocument()
  })

  it("lists the turn's tool sets, marks a change and shows the definitions on demand", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", PROMPT_DOCUMENT)
    http.route("/api/sessions/s1/toolsets", [
      { span_id: "sp-1", turn_index: 0, agent: "agent", hash: "abcdef1234567890", previous_hash: null, changed: false },
      {
        span_id: "sp-2",
        turn_index: 0,
        agent: "agent",
        hash: "99999999aaaaaaaa",
        previous_hash: "abcdef1234567890",
        changed: true,
      },
    ])
    http.route("/api/tool-definitions/abcdef1234567890", [])
    http.route("/api/tool-definitions/99999999aaaaaaaa", [{ name: "add", description: "Add two numbers" }])

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    expect(await screen.findByText("abcdef12")).toBeInTheDocument()
    expect(screen.getAllByText("changed")).toHaveLength(1)

    await user.click(screen.getByRole("button", { name: /model call 2/i }))
    expect(await screen.findByText(/Add two numbers/)).toBeInTheDocument()
  })

  it("says so when the tool sets fail to load", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", PROMPT_DOCUMENT)
    http.route("/api/sessions/s1/toolsets", { detail: "store unavailable" }, 500)

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    const section = await screen.findByRole("region", { name: "Tool sets" })
    expect(section).toHaveTextContent("store unavailable")
  })

  it("names the tools a changed set added, removed and rewrote against the same agent's call before", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", PROMPT_DOCUMENT)
    http.route("/api/sessions/s1/toolsets", [
      { span_id: "sp-1", turn_index: 0, agent: "agent", hash: "aaaaaaaa11111111", previous_hash: null, changed: false },
      // A subagent's call in between has a tool set of its own.
      { span_id: "sp-sub", turn_index: 0, agent: "analyst", hash: "cccccccc33333333", previous_hash: null, changed: false },
      {
        span_id: "sp-2",
        turn_index: 0,
        agent: "agent",
        hash: "bbbbbbbb22222222",
        previous_hash: "aaaaaaaa11111111",
        changed: true,
      },
    ])
    http.route("/api/tool-definitions/cccccccc33333333", [{ name: "kept", description: "same" }])
    http.route("/api/tool-definitions/aaaaaaaa11111111", [
      { name: "kept", description: "same" },
      { name: "gone", description: "old" },
      { name: "edited", description: "before" },
    ])
    http.route("/api/tool-definitions/bbbbbbbb22222222", [
      { name: "kept", description: "same" },
      { name: "edited", description: "after" },
      { name: "fresh", description: "new" },
    ])

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    const changes = await screen.findByLabelText("changes against the call before")
    await waitFor(() => expect(changes).toHaveTextContent("+fresh"))
    expect(changes).toHaveTextContent("−gone")
    expect(changes).toHaveTextContent("~edited")
    expect(changes).not.toHaveTextContent("kept")
  })

  it("shows a unified diff once a turn is picked in the diff picker", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", PROMPT_DOCUMENT)
    http.route("/api/prompt-diff", PROMPT_DIFF)

    renderPage()
    await loaded()

    await user.click(screen.getByRole("tab", { name: "Prompt" }))
    await screen.findByText(/add 1 and 2/)

    await user.click(screen.getByRole("button", { name: /diff against/i }))
    await user.click(screen.getByRole("combobox", { name: "Turn" }))
    await user.click(await screen.findByRole("option", { name: /hello/i }))
    await user.click(screen.getByRole("button", { name: "Diff" }))

    expect(await screen.findByText("+new line")).toBeInTheDocument()
  })

  it("shows the bundle YAML", async () => {
    const user = userEvent.setup()
    routeSession()

    renderPage()
    await loaded()

    await user.click(screen.getByRole("tab", { name: "Artifacts" }))

    expect(await screen.findByText("scenarios: [with_plant]")).toBeInTheDocument()
  })

  it("refreshes the bundle on a live turn span", async () => {
    const user = userEvent.setup()
    routeSession()

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: "Artifacts" }))
    expect(await screen.findByText("scenarios: [with_plant]")).toBeInTheDocument()

    http.route("/api/sessions/s1/artifacts", { bundle: "scenarios: [without_plant]" })
    sse.last()?.emit("open")
    sse.last()?.emit("span", { name: "turn" })

    expect(await screen.findByText("scenarios: [without_plant]")).toBeInTheDocument()
  })

  it("shows an error notice instead of hanging on Loading artifacts… when the request fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/artifacts", { detail: "app unreachable" }, 502)

    renderPage()
    await loaded()

    await user.click(screen.getByRole("tab", { name: "Artifacts" }))

    expect(await screen.findByText("app unreachable")).toBeInTheDocument()
    expect(screen.queryByText(/loading artifacts/i)).not.toBeInTheDocument()
  })

  it("shows an error notice instead of hanging on Loading prompt… for a non-409 failure", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/prompt", { detail: "unknown turn" }, 404)

    renderPage()
    await loaded()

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
    await loaded()

    await user.click(screen.getByRole("tab", { name: "Prompt" }))

    const notice = await screen.findByText("turn has no model request yet")
    expect(notice).toHaveClass("text-muted-foreground")
  })

  it("clears the selected span when a live update moves the effective turn", async () => {
    const user = userEvent.setup()
    routeSession()

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: "Trace" }))

    await user.click(await screen.findByText("chat function:fn:"))
    expect(await screen.findByText("Be terse.")).toBeInTheDocument()

    const secondTurn: ConversationTurn = {
      ...CONVERSATION_TURN,
      index: 1,
      message_id: "m2",
      items: [{ type: "user_text", text: "another question" }],
    }
    http.route("/api/sessions/s1/conversation", { ...CONVERSATION, turns: [CONVERSATION_TURN, secondTurn] })
    http.route("/api/sessions/s1/turns/m2/spans", OTHER_TURN_SPAN_TREE)

    sse.last()?.emit("span", { name: "turn" })

    // The timeline listing the live-appended second turn proves the
    // conversation refetched before the span selection is checked.
    await screen.findByRole("button", { name: /#2/ })
    expect(await screen.findByText("Select a span to see its detail.")).toBeInTheDocument()
    expect(screen.queryByText("Be terse.")).not.toBeInTheDocument()
  })

  it("lists a routed run and selects its turn", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/runs", [{ run_id: "r1", name: "validation run", turn_index: 0 }])

    renderPage()
    await loaded()

    await user.click(screen.getByRole("tab", { name: /runs/i }))

    expect(await screen.findByText("validation run")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /view turn 1/i })).toBeInTheDocument()
  })

  it("keeps the loaded view when a live refetch of the conversation or detail fails", async () => {
    routeSession()
    renderPage()
    await screen.findByText("hi there")
    sse.last()?.emit("open")
    http.route("/api/sessions/s1/conversation", { detail: "conversation unavailable" }, 500)
    http.route("/api/sessions/s1", { detail: "session unavailable" }, 500)
    const before = http.requests.length
    sse.last()?.emit("span", { name: "turn" })
    await waitFor(() => {
      const after = http.requests.slice(before).map((r) => r.path)
      expect(after).toContain("/api/sessions/s1/conversation")
      expect(after).toContain("/api/sessions/s1")
    })
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(screen.queryByText(/unavailable/)).not.toBeInTheDocument()
    expect(screen.getByText("hi there")).toBeInTheDocument()
  })

  it.each([
    ["Artifacts", "/api/sessions/s1/artifacts", "scenarios: [with_plant]"],
    ["Runs", "/api/sessions/s1/runs", "validation run"],
  ])("keeps the loaded %s tab when a refetch of %s fails", async (tab, path, text) => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/runs", [{ run_id: "r1", name: "validation run", turn_index: 0 }])
    const client = testQueryClient()
    renderPage(client)
    await loaded()
    await user.click(screen.getByRole("tab", { name: new RegExp(`^${tab}`, "i") }))
    expect(await screen.findByText(text)).toBeInTheDocument()

    http.route(path, { detail: "tab unavailable" }, 500)
    await refetchAll(client)

    expect(screen.queryByText("tab unavailable")).not.toBeInTheDocument()
    expect(screen.getByText(text)).toBeInTheDocument()
  })

  it("shows an ErrorState with Retry when the conversation query fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/conversation", { detail: "conversation unavailable" }, 500)

    renderPage()

    expect(await screen.findByText("conversation unavailable")).toBeInTheDocument()
    http.route("/api/sessions/s1/conversation", CONVERSATION)
    await user.click(screen.getByRole("button", { name: "Retry" }))
    expect(await loaded()).toBeInTheDocument()
  })

  it("shows an ErrorState when the spans query fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/turns/m1/spans", { detail: "spans unavailable" }, 500)

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: "Trace" }))

    expect(await screen.findByText("spans unavailable")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
  })

  it("shows an ErrorState when the runs query fails", async () => {
    const user = userEvent.setup()
    routeSession()
    http.route("/api/sessions/s1/runs", { detail: "runs unavailable" }, 500)

    renderPage()
    await loaded()
    await user.click(screen.getByRole("tab", { name: /runs/i }))

    expect(await screen.findByText("runs unavailable")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
  })
})
