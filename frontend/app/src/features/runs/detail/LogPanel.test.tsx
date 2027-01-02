/**
 * LogPanel: header counts and links, Copy of the shown lines, the close button
 * and the error styling.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { TaggedLine } from "./timeline-model"
import { LogPanel } from "./LogPanel"

const writeText = vi.fn().mockResolvedValue(undefined)

beforeEach(() => {
  writeText.mockClear()
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true })
})

const LINES: TaggedLine[] = [
  { n: 4, text: "rule solve:", job: 7, error: false },
  { n: 5, text: "Error in rule solve:", job: 7, error: true },
]

const panel = (over: Partial<Parameters<typeof LogPanel>[0]> = {}) => (
  <LogPanel
    runId="r1"
    title="solve · year=2030"
    lines={LINES}
    total={120}
    live={false}
    logState="archived"
    terminal
    dropped={0}
    streamLabel={null}
    onClose={() => {}}
    {...over}
  />
)

describe("LogPanel", () => {
  it("shows the title and the count, no mark and no log notice once archived", () => {
    render(panel({ logState: "archived" }))
    expect(screen.getByText("solve · year=2030")).toBeInTheDocument()
    expect(screen.getByText("2 of 120 lines")).toBeInTheDocument()
    expect(screen.getByText("rule solve:").closest("[data-line]")).not.toHaveAttribute(
      "data-picked",
    )
    expect(screen.queryByText(/Saving log/)).toBeNull()
    expect(screen.queryByText(/truncated/)).toBeNull()
  })

  it("shows the stream state before the count and the dropped-lines notice", () => {
    render(panel({ streamLabel: "cancelling", dropped: 1200 }))
    expect(screen.getByText("cancelling · 2 of 120 lines")).toBeInTheDocument()
    expect(screen.getByText(/1,200 earlier lines dropped/)).toBeInTheDocument()
  })

  it("marks the picked job's lines in the gutter and no others", () => {
    const lines: TaggedLine[] = [...LINES, { n: 6, text: "elsewhere", job: 8, error: false }]
    render(panel({ lines, pickedJob: 7 }))
    const marked = (text: string) => screen.getByText(text).closest("[data-line]")
    expect(marked("rule solve:")).toHaveAttribute("data-picked", "true")
    expect(marked("Error in rule solve:")).toHaveAttribute("data-picked", "true")
    expect(marked("elsewhere")).not.toHaveAttribute("data-picked")
  })

  it("scrolls the first marked line into view when a job is picked", () => {
    const offset = vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockReturnValue(300)
    render(
      panel({ lines: [{ n: 1, text: "setup", job: null, error: false }, ...LINES], pickedJob: 7 }),
    )
    const scroller = screen.getByText("rule solve:").closest("[data-line]")!.parentElement!
    expect(scroller.scrollTop).toBe(292)
    offset.mockRestore()
  })

  it("downloads the full log through the text format", () => {
    render(panel())
    expect(screen.getByRole("link", { name: /download/i })).toHaveAttribute(
      "href",
      "/api/v1/runs/r1/logs?format=text",
    )
  })

  it("copies the shown lines and nothing else", async () => {
    render(panel())
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("rule solve:\nError in rule solve:")
  })

  it("calls onClose from the close button", async () => {
    const onClose = vi.fn()
    render(panel({ onClose }))
    await userEvent.click(screen.getByRole("button", { name: "Close log" }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it("styles error lines as errors and leaves others plain", () => {
    render(panel())
    expect(screen.getByText("Error in rule solve:").closest("[data-line]")).toHaveClass(
      "text-destructive",
    )
    expect(screen.getByText("rule solve:").closest("[data-line]")).not.toHaveClass(
      "text-destructive",
    )
  })

  it("groups the digits of both header counts", () => {
    const lines = Array.from({ length: 1000 }, (_, i) => ({
      n: i + 1,
      text: `line ${i}`,
      job: null,
      error: false,
    }))
    render(panel({ lines, total: 6200 }))
    expect(screen.getByText(/1,000 of 6,200 lines/)).toBeInTheDocument()
  })

  it("says so when there is nothing to show", () => {
    const { rerender } = render(panel({ lines: [], total: 0 }))
    expect(screen.getByText("No log output yet.")).toBeInTheDocument()
    rerender(panel({ lines: [], total: 50 }))
    expect(screen.getByText("No lines for this scope.")).toBeInTheDocument()
  })

  describe("log state on a terminal run", () => {
    it("says no output for none", () => {
      render(panel({ lines: [], total: 0, logState: "none" }))
      expect(screen.getByText("No output.")).toBeInTheDocument()
    })

    it("says log unavailable for lost", () => {
      render(panel({ lines: [], total: 0, logState: "lost" }))
      expect(screen.getByText("Log unavailable.")).toBeInTheDocument()
    })

    it("shows a truncation banner above the archived lines for partial", () => {
      render(panel({ logState: "partial" }))
      expect(screen.getByText("Log truncated: part of the output was lost.")).toBeInTheDocument()
      expect(screen.getByText("rule solve:")).toBeInTheDocument()
    })

    it.each(["archiving", "live", null] as const)("shows saving next to the count for %s", (s) => {
      render(panel({ logState: s }))
      expect(screen.getByText(/Saving log…/)).toBeInTheDocument()
      expect(screen.getByText(/2 of 120 lines/)).toBeInTheDocument()
      expect(screen.getByText("rule solve:")).toBeInTheDocument()
    })

    it("keeps the empty live copy for a run that is not terminal", () => {
      render(panel({ lines: [], total: 0, logState: null, terminal: false, live: true }))
      expect(screen.getByText("No log output yet.")).toBeInTheDocument()
      expect(screen.queryByText(/Saving log/)).toBeNull()
    })
  })
})
