/** ChatPane tests: ChatPane.test.tsx. */
import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { RUN } from "@/test/query-harness"
import {
  http,
  assistantMessage,
  runMonitor,
  settled,
  setup,
  source,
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

  it("fetches the study panel only when the view says the session is in a study", async () => {
    http.route("/api/v1/agent/sessions/s1/study", { study: null })
    setup({ view: { study: false } })

    await screen.findByPlaceholderText(/ask/i)
    await settled()

    expect(http.requests.some((r) => r.path.endsWith("/sessions/s1/study"))).toBe(false)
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
      view: { study: true, monitors: [runMonitor()] },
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

/**
 * jsdom has no layout, so the scroller's geometry is stubbed: a pane `height`
 * tall, the log ending `logEnd` below the content's top, `total` content in all.
 * The global ResizeObserver stub never fires, so a capturing one stands in.
 */
function stubConversationLayout() {
  const observers: ResizeObserverCallback[] = []
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(cb: ResizeObserverCallback) {
        observers.push(cb)
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  return (geometry: { logEnd: number; total: number; height?: number }) => {
    const { logEnd, total, height = 600 } = geometry
    const content = document.querySelector<HTMLElement>('[data-slot="ai-conversation-content"]')!
    const scroller = content.parentElement!
    const log = screen.getByRole("log")
    let scrollTop = 0
    Object.defineProperties(scroller, {
      clientHeight: { configurable: true, get: () => height },
      scrollHeight: { configurable: true, get: () => total },
      scrollTop: {
        configurable: true,
        get: () => scrollTop,
        set: (v: number) => {
          scrollTop = Math.max(0, Math.min(v, total - height))
          scroller.dispatchEvent(new Event("scroll"))
        },
      },
    })
    const rect = (top: number, bottom: number) =>
      ({ top, bottom, left: 0, right: 0, width: 0, height: bottom - top, x: 0, y: top }) as DOMRect
    vi.spyOn(log, "getBoundingClientRect").mockImplementation(() =>
      rect(-scrollTop, logEnd - scrollTop),
    )
    vi.spyOn(content, "getBoundingClientRect").mockImplementation(() =>
      rect(-scrollTop, total - scrollTop),
    )
    act(() => {
      for (const cb of observers) {
        cb([{ contentRect: { height: total } } as ResizeObserverEntry], {} as ResizeObserver)
      }
    })
    return scroller
  }
}

describe("ChatPane following with a notices footer", () => {
  afterEach(() => vi.restoreAllMocks())

  const setupWithNotices = async () => {
    const layout = stubConversationLayout()
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          status: "streaming",
          parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
        }),
      ],
      view: { monitors: [runMonitor()] },
      runs: [{ ...RUN, id: "run-1", status: "RUNNING", configfile: "cfg.yaml" }],
    })
    await screen.findByText("Two networks.")
    await screen.findByText("cfg.yaml")
    return layout
  }

  it("keeps the end of the reply in view when the footer is taller than the pane", async () => {
    const layout = await setupWithNotices()
    const scroller = layout({ logEnd: 800, total: 2000 })

    // The log ends at 800, so its end sits at the viewport's bottom edge at 200.
    await waitFor(() => expect(scroller.scrollTop).toBeCloseTo(200, 0), { timeout: 3000 })
  })

  it("still follows to the very bottom when the footer fits under the reply", async () => {
    const layout = await setupWithNotices()
    const scroller = layout({ logEnd: 1350, total: 1400 })

    // The very bottom: scrollHeight - 1 - clientHeight.
    await waitFor(() => expect(scroller.scrollTop).toBeCloseTo(799, 0), { timeout: 3000 })
  })

  it("keeps the end of the reply in view when the footer nearly fills the pane", async () => {
    const layout = await setupWithNotices()
    const scroller = layout({ logEnd: 800, total: 1401 })

    // The very bottom is 800, which would put the log end at the viewport's top edge.
    await waitFor(() => expect(scroller.scrollTop).toBeCloseTo(200, 0), { timeout: 3000 })
  })

  it("brings the scroll-to-bottom button back to the end of the reply", async () => {
    const layout = await setupWithNotices()
    const scroller = layout({ logEnd: 800, total: 2000 })
    await waitFor(() => expect(scroller.scrollTop).toBeCloseTo(200, 0), { timeout: 3000 })

    act(() => {
      scroller.scrollTop = 0
    })
    const button = await screen.findByRole("button", { name: "Scroll to bottom" })
    fireEvent.click(button)

    await waitFor(() => expect(scroller.scrollTop).toBeCloseTo(200, 0), { timeout: 3000 })
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Scroll to bottom" })).toBeNull(),
    )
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
    setup({ messages: [] })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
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
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})
