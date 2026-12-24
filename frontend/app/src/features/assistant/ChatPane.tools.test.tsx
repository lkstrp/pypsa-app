/** ChatPane tests: ChatPane.tools.test.tsx. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import {
  type TestMessage,
  assistantMessage,
  setup,
  streamingMessage,
  toolCall,
  installChatPaneLifecycle,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane tool calls", () => {
  const toolMessage = assistantMessage({
    parts: {
      version: 1,
      parts: [
        {
          type: "tool-call",
          id: "t1",
          name: "list_networks",
          args: { limit: 5 },
          summary: "3 networks",
        },
      ],
    },
  })

  const twoToolMessage = (overrides: Record<string, unknown> = {}) =>
    assistantMessage({
      parts: {
        version: 1,
        parts: [
          { type: "text", text: "Two networks." },
          {
            type: "tool-call",
            id: "t1",
            name: "list_networks",
            args: { limit: 5 },
            summary: "3 networks",
          },
          {
            type: "tool-call",
            id: "t2",
            name: "get_method",
            args: { metric: "capacity" },
            summary: "12 GW",
          },
        ],
      },
      ...overrides,
    })

  const timeline = (name: RegExp) => screen.findByRole("button", { name })
  const rows = () => document.querySelectorAll('[data-slot="rail-row"]')

  it("folds tool calls away until the timeline and the call are opened", async () => {
    setup({ messages: [toolMessage] })

    const header = await timeline(/^Worked · 1 tool/)
    expect(screen.queryByText("Listed networks")).toBeNull()

    await userEvent.click(header)
    const row = await screen.findByText("Listed networks")
    expect(screen.queryByText(/"limit": 5/)).toBeNull()

    await userEvent.click(row)
    expect(await screen.findByText(/"limit": 5/)).toBeTruthy()
    expect(screen.getByText("3 networks")).toBeTruthy()
  })

  it("gathers every call of a turn into one timeline, a row each", async () => {
    setup({ messages: [twoToolMessage()] })

    await userEvent.click(await timeline(/^Worked · 2 tools/))

    expect(rows()).toHaveLength(2)
    expect(screen.queryByText(/arguments/i)).toBeNull()
  })

  it("unfolds one call without the other", async () => {
    setup({ messages: [twoToolMessage()] })

    await userEvent.click(await timeline(/^Worked · 2 tools/))
    await userEvent.click(screen.getByText("Looked up"))

    expect(await screen.findByText(/"metric": "capacity"/)).toBeTruthy()
    expect(screen.queryByText(/"limit": 5/)).toBeNull()
  })

  it("lists the streamed calls while the turn is still streaming", async () => {
    ScriptedEventSource.script = [
      {
        event: "part",
        message_id: "m2",
        index: 0,
        part: toolCall("t1", "list_networks", { limit: 5 }),
      },
      {
        event: "part",
        message_id: "m2",
        index: 1,
        part: toolCall("t2", "get_statistics", { metric: "capacity" }),
      },
    ]
    setup({ messages: [streamingMessage] })

    await screen.findByText("get_statistics")
    expect(rows()).toHaveLength(2)
    // Each row stays folded, so the arguments are a click away.
    expect(screen.queryByText(/"limit": 5/)).toBeNull()
  })
})

describe("ChatPane tool state", () => {
  const emptyToolTurn = (status: TestMessage["status"]) =>
    assistantMessage({
      status,
      parts: {
        version: 1,
        parts: [{ type: "tool-call", id: "t1", name: "write_report", args: {}, summary: "" }],
      },
    })

  const rowState = () =>
    document.querySelector(`[data-slot="rail-row"] [data-state]`)?.getAttribute("data-state")

  /** The rows only exist once the timeline is open. */
  const openTimeline = async () => {
    await userEvent.click(await screen.findByRole("button", { name: /^Worked/ }))
    expect(await screen.findByText("write_report")).toBeTruthy()
  }

  it("counts a summary-less call as done once the turn has completed", async () => {
    setup({ messages: [emptyToolTurn("complete")] })
    await openTimeline()

    expect(rowState()).toBe("done")
  })

  it("leaves a summary-less call incomplete when the turn was stopped", async () => {
    setup({ messages: [emptyToolTurn("cancelled")] })
    await openTimeline()

    expect(rowState()).toBe("incomplete")
  })
})
