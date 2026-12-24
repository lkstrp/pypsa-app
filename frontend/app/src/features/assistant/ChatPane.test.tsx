/** ChatPane tests: ChatPane.test.tsx. */
import { screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import {
  assistantMessage,
  setup,
  installChatPaneLifecycle,
  userMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane", () => {
  it("shows every exchange of a multi-turn thread in full, with no collapse control", async () => {
    const reply = (id: string, text: string) =>
      assistantMessage({ id, parts: { version: 1, parts: [{ type: "text", text }] } })
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        reply("a1", "First answer\n\nFirst detail"),
        userMessage("Second question", { id: "u2" }),
        reply("a2", "Second answer"),
      ],
    })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    for (const text of ["First question", "First answer", "First detail", "Second question"]) {
      expect(screen.getByText(text)).toBeTruthy()
    }
    expect(screen.queryByRole("button", { name: /collapse|expand/i })).toBeNull()
    expect(screen.queryByRole("button", { expanded: false })).toBeNull()
  })

  it("renders no model picker next to the composer", async () => {
    setup()

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByRole("button", { name: /model/i })).toBeNull()
    expect(screen.queryByRole("combobox")).toBeNull()
  })

  it("shows the composer for the session it was given", async () => {
    setup()
    expect(await screen.findByPlaceholderText(/ask/i)).toBeTruthy()
  })
})

describe("ChatPane empty session", () => {
  it("shows just the composer and log, no hero heading or footer, at both widths", async () => {
    setup({ messages: [] })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "What do you want to model?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })

  it("carries no hero heading or footer in the wide pane either", async () => {
    setup({ messages: [] })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByRole("heading", { name: "What do you want to model?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})

describe("ChatPane autofocus", () => {
  it("leaves the composer unfocused on mount", async () => {
    setup({ messages: [] })

    expect(await screen.findByPlaceholderText(/ask/i)).not.toHaveFocus()
  })
})

describe("ChatPane conversation", () => {
  it("renders the log with a docked composer for a session with turns, no hero", async () => {
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
        }),
      ],
    })

    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "What do you want to model?" })).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})
