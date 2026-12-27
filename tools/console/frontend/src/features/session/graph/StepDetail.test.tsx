/** A seam test for the Graph tab's step detail over the query harness. */
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  CONVERSATION,
  CONVERSATION_TURN,
  SESSION_WALK,
  stubFetch,
  testQueryClient,
  wrapper,
} from "@/test/query-harness"
import type { SessionWalk, WalkStep } from "@/lib/api/queries"
import { StepDetail } from "./StepDetail"

const CONVERSATION_OF_THREE = {
  ...CONVERSATION,
  turns: ["m1", "m2", "m3"].map((message_id, index) => ({ ...CONVERSATION_TURN, index, message_id })),
}

const PAYLOAD: NonNullable<WalkStep["payload"]> = {
  received: { run_id: "run-1" },
  received_note: "Resumed after the run failed.",
  report: { cause: "infeasible CO2 limit" },
  report_note: "Delivered late.",
  values: { study_id: "std-1" },
}

const onPickStep = vi.fn()
const onOpenTrace = vi.fn()

beforeEach(() => {
  const http = stubFetch()
  http.route("/api/sessions/s1/conversation", CONVERSATION_OF_THREE)
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

/** The detail of step `seq` of the scripted walk, with `changes` applied to it. */
function show(seq: number, changes: Partial<WalkStep> = {}, walk: SessionWalk = SESSION_WALK) {
  const step = { ...walk.steps[seq - 1], ...changes }
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <StepDetail sessionId="s1" walk={walk} step={step} onPickStep={onPickStep} onOpenTrace={onOpenTrace} />
    </Wrapper>,
  )
  return userEvent.setup()
}

/** The value beside `label` in the facts list. */
const row = (label: string) => screen.getByText(label, { selector: "dt" }).nextElementSibling
const block = (title: string) => screen.getByRole("region", { name: title })

describe("Step detail", () => {
  it.each([
    [1, "start"],
    [2, "chat ↳ diagnosis"],
    [4, "chat → study_scope"],
  ])("names how step %i was entered", (seq, entry) => {
    show(seq)

    expect(row("entered")).toHaveTextContent(entry)
  })

  it("shows the branch, status and turns numbered as in the timeline", async () => {
    show(2, { turns: ["m2", "m3"] })

    expect(screen.getByRole("heading", { name: "Step 2 · diagnosis" })).toBeInTheDocument()
    expect(row("branch")).toHaveTextContent("b1 · blocking")
    expect(row("status")).toHaveTextContent("closed")
    expect(await screen.findByText("#2, #3")).toBeInTheDocument()
  })

  it("calls the running step current and counts its time to now", () => {
    vi.useFakeTimers({ now: new Date("2026-01-01T08:01:51Z"), shouldAdvanceTime: false })
    show(9)

    expect(row("status")).toHaveTextContent("current")
    // Opened at 08:00:21.
    expect(row("time open")).toHaveTextContent("1 min 30 s")
  })

  it.each([
    ["2026-01-01T10:05:21Z", "2 h 5 min"],
    ["2026-01-02T09:00:21Z", "1 d 1 h"],
  ])("counts time open until %s in larger units", (now, shown) => {
    vi.useFakeTimers({ now: new Date(now), shouldAdvanceTime: false })
    show(9)

    expect(row("time open")).toHaveTextContent(shown)
  })

  it("counts a closed step's time to its end", () => {
    show(4)

    expect(row("time open")).toHaveTextContent("6.0 s")
  })

  it("shows what was received, the values written and the report with where it went", () => {
    show(2, { payload: PAYLOAD })

    expect(block("Received")).toHaveTextContent('"run_id": "run-1"')
    expect(block("Received")).toHaveTextContent("Resumed after the run failed.")
    expect(block("Values written")).toHaveTextContent('"study_id": "std-1"')
    expect(block("Report")).toHaveTextContent("done, to step 1 (chat)")
    expect(block("Report")).toHaveTextContent('"cause": "infeasible CO2 limit"')
    expect(block("Report")).toHaveTextContent("Delivered late.")
    expect(screen.queryByText(/not exported/)).not.toBeInTheDocument()
  })

  it("says nothing was received for an empty payload", () => {
    show(1, { payload: { received: {}, received_note: null, report: null, report_note: null, values: {} } })

    expect(block("Received")).toHaveTextContent("nothing received")
    expect(screen.queryByRole("region", { name: "Report" })).not.toBeInTheDocument()
  })

  it("says once that a payload was not exported, in place of its blocks", () => {
    show(2, { payload: null })

    expect(screen.getAllByText("not exported at this telemetry level")).toHaveLength(1)
    for (const name of ["Received", "Values written", "Report"]) {
      expect(screen.queryByRole("region", { name })).not.toBeInTheDocument()
    }
  })

  it("keeps the report's outcome when the payload was not exported", () => {
    show(2, { payload: null, outcome: "failed" })

    expect(row("outcome")).toHaveTextContent("failed")
  })

  it("links a taken edge to the steps that took it", async () => {
    const user = show(1)

    const edge = screen.getByRole("listitem", { name: "→ study_scope" })
    expect(edge).toHaveTextContent("taken")
    await user.click(within(edge).getByRole("button", { name: "step 4" }))
    expect(onPickStep).toHaveBeenCalledWith("s4")
    expect(screen.getByRole("listitem", { name: "↳ bundle_review" })).toHaveTextContent(/open$/)
  })

  it.each([
    [false, "closed: run_settled was false"],
    [null, "closed: run_settled was not set"],
    [0, "closed: run_settled was 0"],
  ])("names the fact that closed an edge when it read %s", (value, text) => {
    const [edge] = SESSION_WALK.steps[4].edges!
    show(5, { edges: [{ ...edge, value }] })

    expect(screen.getByRole("listitem", { name: "→ study_results" })).toHaveTextContent(text)
  })

  it("says when a condition cannot be read from the facts", () => {
    const [edge] = SESSION_WALK.steps[4].edges!
    show(5, { edges: [{ ...edge, state: "unknown", fact: null, value: null }] })

    expect(screen.getByRole("listitem", { name: "→ study_results" })).toHaveTextContent(
      "condition not readable from the facts",
    )
  })

  it("says the definition of this version is not stored", () => {
    show(1, { edges: null }, { ...SESSION_WALK, definition_held: false })

    expect(block("Edges out")).toHaveTextContent("The console does not store the definition of this version.")
  })

  it("says the stored definition lacks the step's node", () => {
    show(1, { edges: null })

    expect(block("Edges out")).toHaveTextContent("The session's latest graph version does not have this node.")
  })

  it("opens the step's span in Trace", async () => {
    const trace = { message_id: "m2", span_id: "sp-9" }
    const user = show(2, { trace })

    await user.click(await screen.findByRole("button", { name: "Open in Trace" }))
    expect(onOpenTrace).toHaveBeenCalledWith(trace)
    expect(screen.queryByRole("button", { name: /replay/i })).not.toBeInTheDocument()
  })

  it("offers no jump for a step without a span", () => {
    show(2, { trace: null })

    expect(screen.queryByRole("button", { name: "Open in Trace" })).not.toBeInTheDocument()
  })
})
