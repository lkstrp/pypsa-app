/** A seam test for the Session page's Graph tab over the query harness. */
import { Route, Routes } from "react-router"
import { act, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  CONVERSATION,
  CONVERSATION_TURN,
  GRAPH_DEFINITION,
  SESSION_DETAIL,
  SESSION_WALK,
  stubEventSource,
  stubFetch,
  testQueryClient,
  wrapper,
  type EventSourceStub,
  type FetchStub,
} from "@/test/query-harness"
import type { SpanDetail, SpanNode } from "@/lib/api/client"
import type { SessionWalk } from "@/lib/api/queries"
import { SessionPage } from "../SessionPage"

/** The lane labels' width, which the arrows are drawn past. */
const LABEL_WIDTH = 176
/** `GRAPH_DEFINITION.hash` as a literal, which the route stub's schema check needs. */
const HASH = "5a9e69d2e7adc8816d28de544652b3341dd7333f86f8e755f12fab4a90b9510c"

const ONE_STEP_ON: SessionWalk = {
  ...SESSION_WALK,
  current_step_id: "s10",
  steps: [
    ...SESSION_WALK.steps.slice(0, -1),
    { ...SESSION_WALK.steps[8], status: "closed", closed_at: "2026-01-01T08:00:23Z" },
    { ...SESSION_WALK.steps[8], id: "s10", seq: 10, node_id: "study_bundle", opened_at: "2026-01-01T08:00:23Z" },
  ],
}

let http: FetchStub
let sse: EventSourceStub

beforeEach(() => {
  http = stubFetch()
  sse = stubEventSource()
  http.route("/api/sessions", [SESSION_DETAIL.row])
  http.route("/api/sessions/s1", SESSION_DETAIL)
  http.route("/api/sessions/s1/conversation", CONVERSATION)
  http.route("/api/failure-modes", [])
  http.route(`/api/graph/definitions/${HASH}`, GRAPH_DEFINITION)
})

afterEach(() => vi.useRealTimers())

async function openGraph(walk: SessionWalk = SESSION_WALK) {
  http.route("/api/sessions/s1/walk", walk)
  const user = userEvent.setup()
  const Wrapper = wrapper(testQueryClient(), ["/sessions/s1"])
  render(
    <Wrapper>
      <Routes>
        <Route path="/sessions/:sessionId" element={<SessionPage />} />
      </Routes>
    </Wrapper>,
  )
  await user.click(await screen.findByRole("tab", { name: "Graph" }))
  return user
}

const bar = (seq: number) => screen.getByRole("button", { name: new RegExp(`^Step ${seq},`) })
const arrowsDrawn = () => within(screen.getByRole("group", { name: "Calls and reports" })).getAllByRole("img")
const loaded = () => screen.findByRole("button", { name: /^Step 1,/ })
const map = () => screen.findByRole("region", { name: "Where this step sits in the graph" })
const node = async (id: string) => within(await map()).findByRole("button", { name: new RegExp(`^${id},`) })

/** Three turns, the diagnosis step's first span being `sp-2` of the second. */
function routeTurns() {
  const turns = ["m1", "m2", "m3"].map((message_id, index) => ({ ...CONVERSATION_TURN, index, message_id }))
  http.route("/api/sessions/s1/conversation", { ...CONVERSATION, turns })
  http.route("/api/sessions/s1/turns/m1/spans", [turnSpan("sp-1")])
  http.route("/api/sessions/s1/turns/m2/spans", [turnSpan("sp-2")])
  http.route("/api/sessions/s1/turns/m3/spans", [turnSpan("sp-3")])
  const { children: _, ...span } = turnSpan("sp-2")
  const detail: SpanDetail = {
    ...span,
    session_id: "s1",
    message_id: "m2",
    trace_id: "t2",
    status_message: null,
    scope: null,
    attributes: {},
    resource: {},
  }
  http.route("/api/spans/sp-2", detail)
}

const turnSpan = (span_id: string): SpanNode => ({
  span_id,
  parent_span_id: null,
  name: `span ${span_id}`,
  operation: null,
  kind: 1,
  status_code: 0,
  start_ns: 0,
  end_ns: 1_000_000,
  duration_ms: 1,
  model: null,
  tool_name: null,
  agent_name: null,
  input_tokens: null,
  output_tokens: null,
  children: [],
})

const WALK_WITH_TRACE: SessionWalk = {
  ...SESSION_WALK,
  steps: SESSION_WALK.steps.map((s) =>
    s.id === "s2" ? { ...s, turns: ["m2"], trace: { message_id: "m2", span_id: "sp-2" } } : s,
  ),
}

describe("Graph tab", () => {
  it("sits after Trace and draws one lane per branch, main first, with its steps in order", async () => {
    await openGraph()
    await loaded()

    const tabs = screen.getAllByRole("tab").map((t) => t.textContent)
    expect(tabs.indexOf("Graph")).toBe(tabs.indexOf("Trace") + 1)

    const lanes = screen.getAllByRole("group", { name: /^Lane/ })
    expect(lanes.map((l) => l.getAttribute("aria-label"))).toEqual([
      "Lane main, chat",
      "Lane b1, diagnosis, blocking",
      "Lane b2, watch, non-blocking",
      "Lane b3, bundle_review, blocking",
      "Lane b4, watch, non-blocking, open",
    ])
    const bars = (lane: HTMLElement) => within(lane).getAllByRole("button").map((b) => b.getAttribute("aria-label"))
    expect(bars(lanes[0])).toEqual([
      "Step 1, chat, closed, opened 08:00",
      "Step 4, study_scope, closed, opened 08:00",
      "Step 5, study_bundle, closed, opened 08:00",
      "Step 8, chat, closed, opened 08:00",
      "Step 9, study_scope, current, opened 08:00",
    ])
    expect(bars(lanes[4])).toEqual(["Step 7, watch, waiting, opened 08:00"])
    expect(screen.getByText(/bar length is not proportional/)).toBeInTheDocument()
  })

  it("marks the open branch with a dashed outline and the current step in c3", async () => {
    await openGraph()
    await loaded()

    const open = screen.getByRole("group", { name: /, open$/ })
    expect(within(open).getByText(/· open/)).toBeInTheDocument()
    expect(bar(7)).toHaveClass("border-dashed")
    expect(bar(3)).not.toHaveClass("border-dashed")
    expect(bar(9)).toHaveClass("border-c3")
    expect(bar(9)).toHaveTextContent("current")
    expect(bar(8)).not.toHaveClass("border-c3")
  })

  it("drops an arrow from each spawning step and returns one to the step holding the report", async () => {
    await openGraph()
    await loaded()

    const arrows = arrowsDrawn().map((a) => a.getAttribute("aria-label"))
    expect(arrows).toEqual([
      "step 1 spawns step 2",
      "step 2 reports done to step 1",
      "step 1 spawns step 3",
      "step 3 reports done to step 4",
      "step 5 spawns step 6",
      "step 6 reports done to step 5",
      "step 5 spawns step 7",
    ])

    // The first watch leaves its own bar and lands on step 4's, not on the step that spawned it.
    const ends = screen.getByRole("img", { name: "step 3 reports done to step 4" }).querySelector("path")!
    const [x1, x2] = [...ends.getAttribute("d")!.matchAll(/[ML](-?[\d.]+),/g)].map((m) => Number(m[1]) - LABEL_WIDTH)
    const range = (seq: number) => {
      const left = parseFloat(bar(seq).style.left)
      return [left, left + parseFloat(bar(seq).style.width)]
    }
    const isWithin = (x: number, [from, to]: number[]) => x >= from && x <= to
    expect(isWithin(x1, range(3))).toBe(true)
    expect(isWithin(x2, range(4))).toBe(true)
    expect(isWithin(x2, range(1))).toBe(false)
  })

  it("draws no arrow whose end it does not know", async () => {
    await openGraph({
      ...SESSION_WALK,
      steps: SESSION_WALK.steps.filter((s) => s.id !== "s1"),
      branches: SESSION_WALK.branches.map((b) => (b.id === "b3" ? { ...b, report_to: null } : b)),
    })
    await screen.findByRole("button", { name: /^Step 2,/ })

    expect(arrowsDrawn().map((a) => a.getAttribute("aria-label"))).toEqual([
      "step 3 reports done to step 4",
      "step 5 spawns step 6",
      "step 5 spawns step 7",
    ])
  })

  it("moves an untouched selection with the live session", async () => {
    await openGraph()
    await loaded()
    expect(bar(9)).toHaveAttribute("aria-pressed", "true")

    http.route("/api/sessions/s1/walk", ONE_STEP_ON)
    act(() => sse.last()?.emit("span", { name: "turn" }))

    await screen.findByRole("button", { name: /^Step 10,/ })
    expect(bar(10)).toHaveAttribute("aria-pressed", "true")
    expect(bar(9)).toHaveAttribute("aria-pressed", "false")
  })

  it("keeps a chosen step through a live update", async () => {
    const user = await openGraph()
    await loaded()
    bar(5).focus()
    await user.keyboard("{Enter}")
    expect(bar(5)).toHaveAttribute("aria-pressed", "true")

    http.route("/api/sessions/s1/walk", ONE_STEP_ON)
    act(() => sse.last()?.emit("span", { name: "turn" }))

    await screen.findByRole("button", { name: /^Step 10,/ })
    expect(bar(5)).toHaveAttribute("aria-pressed", "true")
    expect(bar(10)).toHaveAttribute("aria-pressed", "false")
  })

  it("keeps a chosen step across a tab switch", async () => {
    const user = await openGraph()
    await loaded()
    await user.click(bar(5))

    await user.click(screen.getByRole("tab", { name: "Conversation" }))
    expect(screen.queryByRole("button", { name: /^Step 5,/ })).not.toBeInTheDocument()
    await user.click(screen.getByRole("tab", { name: "Graph" }))

    await loaded()
    expect(bar(5)).toHaveAttribute("aria-pressed", "true")
    expect(bar(9)).toHaveAttribute("aria-pressed", "false")
  })

  it("selects the last step when none is current", async () => {
    await openGraph({ ...SESSION_WALK, current_step_id: null })
    await loaded()

    expect(bar(9)).toHaveAttribute("aria-pressed", "true")
  })

  it.each([
    [
      "no_graph_attributes" as const,
      "This session's spans carry no graph data. It was recorded before the app exported its walk.",
    ],
    ["no_spans" as const, "No spans yet."],
  ])("names why there is no walk for %s", async (missing, text) => {
    await openGraph({ ...SESSION_WALK, missing, current_step_id: null, branches: [], steps: [] })

    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^Step/ })).not.toBeInTheDocument()
  })

  it("polls while the console does not hold the definition the spans name", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    await openGraph({ ...SESSION_WALK, definition_held: false })
    await loaded()
    const reads = () => http.requests.filter((r) => r.path === "/api/sessions/s1/walk").length
    expect(reads()).toBe(1)

    http.route("/api/sessions/s1/walk", SESSION_WALK)
    await act(() => vi.advanceTimersByTimeAsync(5000))
    expect(reads()).toBe(2)

    await act(() => vi.advanceTimersByTimeAsync(15000))
    expect(reads()).toBe(2)
  })

  it("marks the selected step's node and entry edge on the map, and colours the taken edges", async () => {
    const user = await openGraph()
    await loaded()
    await user.click(bar(5))

    expect(await node("study_bundle")).toHaveAttribute("aria-pressed", "true")
    expect(await node("chat")).toHaveAttribute("aria-pressed", "false")
    const edge = async (name: string) => within(await map()).getByRole("img", { name: new RegExp(`^${name},`) })
    expect(await edge("next from study_scope to study_bundle")).toHaveAccessibleName(/, taken, selected$/)
    expect(await edge("next from chat to study_scope")).toHaveAccessibleName(/, taken$/)
    expect(await edge("next from study_bundle to study_results")).toHaveAccessibleName(/, not taken$/)
    expect(await node("study_scope")).toHaveAccessibleName(/, current$/)
    expect(await node("study_results")).toHaveAccessibleName(/, not visited$/)
  })

  it("selects a visited node's latest step from the map", async () => {
    const user = await openGraph()
    await loaded()

    await user.click(await node("chat"))
    expect(bar(8)).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("heading", { name: "Step 8 · chat" })).toBeInTheDocument()

    await user.click(await node("study_results"))
    expect(bar(8)).toHaveAttribute("aria-pressed", "true")
  })

  it("scrolls the lanes, not the page, to a selected step out of view", async () => {
    vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(400)
    const scrolled = vi.spyOn(Element.prototype, "scrollLeft", "set")
    const user = await openGraph()
    await loaded()

    // The current step, selected on open, lies past the pane's right edge.
    const current = bar(9)
    const right = LABEL_WIDTH + parseFloat(current.style.left) + parseFloat(current.style.width)
    expect(scrolled.mock.lastCall?.[0]).toBeGreaterThanOrEqual(right - 400)

    // The first step lies left of that, under the sticky labels unless scrolled back.
    scrolled.mockClear()
    await user.click(bar(1))
    expect(scrolled.mock.lastCall?.[0]).toBeLessThanOrEqual(parseFloat(bar(1).style.left))
    vi.restoreAllMocks()
  })

  it("offers a retry when the definition cannot be fetched", async () => {
    http.route(`/api/graph/definitions/${HASH}`, { detail: "boom" }, 500)
    await openGraph()

    expect(await within(await map()).findByRole("alert")).toHaveTextContent("boom")
    expect(within(await map()).getByRole("button", { name: "Retry" })).toBeInTheDocument()
    expect(bar(1)).toBeInTheDocument()
  })

  it("hides the map for a definition the console does not hold, and keeps the lanes", async () => {
    await openGraph({
      ...SESSION_WALK,
      definition_held: false,
      steps: SESSION_WALK.steps.map((s) => ({ ...s, edges: null })),
    })
    await loaded()

    expect(screen.getByRole("region", { name: "Step detail" })).toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "Where this step sits in the graph" })).not.toBeInTheDocument()
    expect(screen.getAllByRole("group", { name: /^Lane/ })).toHaveLength(5)
    expect(http.requests.filter((r) => r.path.startsWith("/api/graph/"))).toEqual([])
  })

  it.each([[undefined], ["#1"]])(
    "jumps to the step's turn and span in Trace with %s selected in the timeline",
    async (picked) => {
      routeTurns()
      const user = await openGraph(WALK_WITH_TRACE)
      await loaded()
      const timeline = (turn: string) => screen.getByRole("button", { name: new RegExp(`^${turn} `) })
      if (picked) await user.click(timeline(picked))
      await user.click(bar(2))

      await user.click(screen.getByRole("button", { name: "Open in Trace" }))

      expect(screen.getByRole("tab", { name: "Trace" })).toHaveAttribute("aria-selected", "true")
      expect(await screen.findByRole("button", { name: /^span sp-2/ })).toHaveAttribute("data-selected")
      expect(timeline("#2")).toHaveAttribute("data-selected")
    },
  )
})
