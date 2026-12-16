import { describe, expect, it } from "vitest"
import {
  answerMessage,
  askMessage,
  assistantMessage,
  eventMessage,
  textCard,
  toolCall,
  userMessage,
} from "./chat-pane.test.fixtures"
import { assistantStatus, exchangeAsk, exchangeOutcome, groupExchanges } from "./thread"

const reply = (id: string, text: string, over = {}) =>
  assistantMessage({ id, parts: { version: 1, parts: [{ type: "text", text }] }, ...over })

describe("groupExchanges", () => {
  it("groups user and assistant rows by ask", () => {
    const [a, b] = groupExchanges([
      userMessage("one", { id: "u1" }),
      reply("a1", "first"),
      userMessage("two", { id: "u2" }),
      reply("a2", "second"),
    ])
    expect(a!.key).toBe("u1")
    expect(a!.rows.map((r) => r.id)).toEqual(["a1"])
    expect(b!.key).toBe("u2")
    expect(b!.ask?.id).toBe("u2")
    expect(b!.rows.map((r) => r.id)).toEqual(["a2"])
  })

  it("puts rows before the first user row in a lead exchange", () => {
    const [lead, next] = groupExchanges([reply("a0", "hi"), userMessage("q", { id: "u1" })])
    expect(lead).toMatchObject({ key: "lead", ask: undefined })
    expect(lead!.rows.map((r) => r.id)).toEqual(["a0"])
    expect(next!.key).toBe("u1")
  })

  it("keeps event rows and several replies in one exchange", () => {
    const out = groupExchanges([
      userMessage("q", { id: "u1" }),
      reply("a1", "x"),
      eventMessage({ id: "e1" }),
      reply("a2", "y"),
    ])
    expect(out).toHaveLength(1)
    expect(out[0]!.rows.map((r) => r.id)).toEqual(["a1", "e1", "a2"])
  })
})

describe("exchangeOutcome", () => {
  const ex = (...rows: ReturnType<typeof reply>[]) =>
    groupExchanges([userMessage("q"), ...rows])[0]!

  it("takes the first non-empty text line, stripped of markdown", () => {
    expect(exchangeOutcome(ex(reply("a", "\n\n## **Done** with `x`\nmore")))).toBe("Done with x")
  })

  it("cuts long text at 120 chars with an ellipsis", () => {
    const out = exchangeOutcome(ex(reply("a", "a".repeat(200))))
    expect(out).toBe(`${"a".repeat(119)}…`)
  })

  it("reports stopped and failed replies", () => {
    expect(exchangeOutcome(ex(reply("a", "x", { status: "cancelled" })))).toBe("Stopped")
    expect(exchangeOutcome(ex(reply("a", "x", { status: "error" })))).toBe("Failed")
  })

  it("reads an ask batch as its plain text", () => {
    expect(exchangeOutcome(ex(askMessage([textCard])))).toBe("A few questions first.")
  })

  it("says No reply when there is no text", () => {
    expect(exchangeOutcome(ex(assistantMessage()))).toBe("No reply")
    expect(exchangeOutcome(groupExchanges([userMessage("q")])[0]!)).toBe("No reply")
  })
})

describe("exchangeAsk", () => {
  it("returns the first line of the user text", () => {
    expect(exchangeAsk(groupExchanges([userMessage("first\nsecond")])[0]!)).toBe("first")
  })

  it("falls back to a topic-start label for an empty ask", () => {
    const ex = groupExchanges([userMessage("")])[0]!
    expect(exchangeAsk(ex)).toBe("Started from a topic")
  })

  it("labels an exchange opened by question-card answers as answered, not as a topic start", () => {
    const ex = groupExchanges([
      answerMessage([{ question_id: "q1", key: "k1", other: false, values: ["Yes"] }]),
    ])[0]!
    expect(exchangeAsk(ex)).toBe("Answered questions")
  })
})

describe("assistantStatus", () => {
  const base = { messages: [], monitors: [], gated: false }
  const streaming = (...parts: ReturnType<typeof toolCall>[]) => [
    userMessage("q"),
    assistantMessage({ status: "streaming", parts: { version: 1, parts } }),
  ]

  it("is ready by default", () => {
    expect(assistantStatus(base)).toEqual({ phrase: "ready", busy: false })
  })

  it("puts gated first", () => {
    expect(assistantStatus({ ...base, messages: streaming(), gated: true })).toEqual({
      phrase: "not set up",
      busy: false,
    })
  })

  it.each([
    ["save_report", "writing the report"],
    ["edit_report", "writing the report"],
    ["run_python", "running code"],
    ["run_shell", "running code"],
    ["read_file", "reading the project"],
    ["list_networks", "reading the project"],
    ["write_file", "editing files"],
    ["something_else", "working"],
  ])("names the running tool %s", (name, phrase) => {
    expect(assistantStatus({ ...base, messages: streaming(toolCall("t1", name)) })).toEqual({
      phrase,
      busy: true,
    })
  })

  it("is thinking while live without a running tool", () => {
    expect(assistantStatus({ ...base, messages: streaming() })).toEqual({
      phrase: "thinking",
      busy: true,
    })
    const done = { ...toolCall("t1", "run_python"), summary: "ran" } as ReturnType<typeof toolCall>
    expect(assistantStatus({ ...base, messages: streaming(done) }).phrase).toBe("thinking")
  })

  it("waits for the user on an open ask batch", () => {
    expect(
      assistantStatus({ ...base, messages: [userMessage("q"), askMessage([textCard])] }),
    ).toEqual({ phrase: "waiting for you", busy: false })
  })

  it("watches a run that is not terminal", () => {
    expect(
      assistantStatus({ ...base, monitors: [{ kind: "run", run_status: "RUNNING" }] }),
    ).toEqual({ phrase: "watching the run", busy: true })
    expect(
      assistantStatus({ ...base, monitors: [{ kind: "run", run_status: "COMPLETED" }] }).phrase,
    ).toBe("ready")
    expect(assistantStatus({ ...base, monitors: [{ kind: "clone" }] }).phrase).toBe("ready")
  })
})
