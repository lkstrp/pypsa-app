/** ChatPane tests: ChatPane.test.tsx. */
import { act, screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { RUN } from "@/test/query-harness"
import {
  http,
  assistantMessage,
  runMonitor,
  setFill,
  settled,
  setup,
  source,
  installChatPaneLifecycle,
  userMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane", () => {
  it("shows the composer for the session it was given", async () => {
    setup()
    expect(await screen.findByPlaceholderText(/ask/i)).toBeTruthy()
  })

  it("renders the monitor card from the view's monitors, and drops it on a monitors frame", async () => {
    setup({
      view: { monitors: [runMonitor()] },
      runs: [{ ...RUN, id: "run-1", status: "RUNNING", configfile: "cfg.yaml" }],
    })

    await screen.findByText("cfg.yaml")
    await settled()
    act(() => source().emit({ event: "monitors", monitors: [] }))

    await waitFor(() => expect(screen.queryByText("cfg.yaml")).toBeNull())
  })

  it("shows the study review and monitor cards at the end of the conversation's scroller", async () => {
    http.route("/api/v1/agent/sessions/s1/study", {
      study: {
        id: "st1",
        stage: "pre-bundle",
        specs: {},
        bundle: {},
        review_current: true,
        review: {
          outcome: "reviewed",
          plain_summary: "One change cannot take effect.",
          dry_run_ok: true,
          dry_run_tail: "",
          findings: [],
        },
      },
    })
    setup({
      view: { skills: ["study"], monitors: [runMonitor()] },
      runs: [{ ...RUN, id: "run-1", status: "RUNNING", configfile: "cfg.yaml" }],
    })

    const review = await screen.findByText("One change cannot take effect.")
    const monitor = await screen.findByText("cfg.yaml")
    const composer = screen.getByPlaceholderText(/ask/i)
    const before = (a: Node, b: Node) =>
      Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)
    expect(before(review, monitor)).toBe(true)
    expect(before(monitor, composer)).toBe(true)
    // One scroller for the pane: the cards scroll with the conversation, outside
    // the live log so they are not announced as messages.
    const scroller = document.querySelector('[data-slot="ai-conversation"]')
    expect(scroller?.contains(review)).toBe(true)
    expect(scroller?.contains(monitor)).toBe(true)
    expect(screen.getByRole("log").contains(review)).toBe(false)
    expect(scroller?.contains(composer)).toBe(false)
  })
})

describe("ChatPane empty session", () => {
  it("shows just the composer and log, no hero heading or footer, at both widths", async () => {
    setup({ messages: [] })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })

  it("carries no hero heading or footer in the wide pane either", async () => {
    setup({ messages: [], fill: true })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})

describe("ChatPane autofocus", () => {
  it("focuses the composer on mount when filling", async () => {
    setup({ messages: [], fill: true })

    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(box).toHaveFocus())
  })

  it("leaves the composer unfocused in the side pane", async () => {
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
      fill: true,
    })

    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})

describe("ChatPane composer focus", () => {
  it("focuses the composer when fill flips on for an already-mounted pane", async () => {
    setup({ fill: false })
    const box = await screen.findByPlaceholderText(/ask/i)
    expect(document.activeElement).not.toBe(box)
    act(() => setFill(true))
    await waitFor(() => expect(document.activeElement).toBe(box))
  })
})
