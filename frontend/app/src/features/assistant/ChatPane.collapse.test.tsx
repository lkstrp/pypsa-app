/** ChatPane tests: ChatPane.collapse.test.tsx. */
import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import {
  answerMessage,
  askMessage,
  assistantMessage,
  choiceCard,
  installChatPaneLifecycle,
  setup,
  source,
  streamingMessage,
  userMessage,
  type TestMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

const reply = (id: string, text: string, overrides: Partial<TestMessage> = {}) =>
  assistantMessage({
    id,
    parts: { version: 1, parts: [{ type: "text", text }] },
    ...overrides,
  })

const threeExchanges = () => [
  userMessage("First question", { id: "u1" }),
  reply("a1", "First answer"),
  userMessage("Second question", { id: "u2" }),
  reply("a2", "Second answer"),
  userMessage("Third question", { id: "u3" }),
  reply("a3", "Third answer"),
]

describe("ChatPane collapsed exchanges", () => {
  it("renders every exchange but the last as a collapsed row", async () => {
    setup({ messages: threeExchanges() })

    expect(await screen.findByText("Third answer")).toBeTruthy()
    const rows = screen.getAllByRole("button", { expanded: false })
    expect(rows.map((r) => r.textContent)).toEqual([
      "First questionFirst answer",
      "Second questionSecond answer",
    ])
    expect(screen.getByText("Third question")).toBeTruthy()
  })

  it("shows the reply of a collapsed row on click and hides it on a second click", async () => {
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        reply("a1", "First line\n\nHidden detail"),
        userMessage("Second question", { id: "u2" }),
        reply("a2", "Second answer"),
      ],
    })
    await screen.findByText("Second answer")
    expect(screen.queryByText("Hidden detail")).toBeNull()

    await userEvent.click(screen.getByRole("button", { name: /First question/ }))
    expect(screen.getByText("Hidden detail")).toBeTruthy()

    const collapse = screen.getByRole("button", { expanded: true })
    await userEvent.click(collapse)
    expect(screen.queryByText("Hidden detail")).toBeNull()
  })

  it("keeps the live reply in the full last exchange while earlier ones stay collapsed", async () => {
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        reply("a1", "First answer"),
        userMessage("Second question", { id: "u2" }),
        streamingMessage,
      ],
    })

    expect(await screen.findByRole("button", { name: "Stop" })).toBeTruthy()
    expect(screen.getAllByRole("button", { expanded: false })).toHaveLength(1)
    expect(screen.getByText("Second question")).toBeTruthy()
  })

  it("collapses the previous exchange when a new send arrives", async () => {
    setup({ messages: [userMessage("First question", { id: "u1" }), reply("a1", "First answer")] })
    expect(await screen.findByText("First answer")).toBeTruthy()
    expect(screen.queryAllByRole("button", { expanded: false })).toHaveLength(0)
    expect(screen.queryByRole("button", { name: /First question/ })).toBeNull()

    act(() => {
      source().emit({ event: "message", message: userMessage("Next", { id: "u2" }) })
      source().emit({
        event: "message",
        message: assistantMessage({ id: "a2", status: "queued", prompt_id: "u2" }),
      })
    })

    expect(await screen.findByRole("button", { name: /First question/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    )
    expect(screen.queryByRole("button", { expanded: true })).toBeNull()
  })

  it("keeps an exchange the user expanded open when a new send arrives", async () => {
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        reply("a1", "First answer"),
        userMessage("Second question", { id: "u2" }),
        reply("a2", "Second answer"),
      ],
    })
    await screen.findByText("Second answer")
    await userEvent.click(screen.getByRole("button", { name: /First question/ }))

    act(() => {
      source().emit({ event: "message", message: userMessage("Third", { id: "u3" }) })
      source().emit({
        event: "message",
        message: assistantMessage({ id: "a3", status: "queued", prompt_id: "u3" }),
      })
    })

    expect(await screen.findByText("Third")).toBeTruthy()
    expect(screen.getAllByRole("button", { name: "Collapse exchange" })).toHaveLength(1)
  })

  it("never reads an earlier exchange as waiting for an answer once the next user row followed", async () => {
    setup({
      messages: [
        userMessage("Plan it", { id: "u1" }),
        askMessage([choiceCard], { id: "a1" }),
        answerMessage([{ question_id: choiceCard.id, values: ["x"] }] as never, undefined, {
          id: "u2",
        }),
        reply("a2", "Done"),
      ],
    })
    await screen.findByText("Done")

    const row = screen.getByRole("button", { expanded: false })
    expect(within(row).queryByText("Waiting for your answer")).toBeNull()
  })
})
