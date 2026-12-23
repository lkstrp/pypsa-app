import { describe, expect, it } from "vitest"
import {
  askMessage,
  assistantMessage,
  textCard,
  toolCall,
  userMessage,
} from "./chat-pane.test.fixtures"
import { assistantStatus } from "./thread"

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
    ["save_document", "writing the document"],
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
