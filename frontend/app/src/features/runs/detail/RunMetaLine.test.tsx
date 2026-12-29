import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { RUN } from "@/test/query-harness"
import { RunMetaLine } from "./RunMetaLine"

describe("RunMetaLine budget cancel", () => {
  it("shows the budget text for a run cancelled for budget", () => {
    render(<RunMetaLine run={{ ...RUN, cancelled_for_budget: true }} projectName={undefined} />)
    expect(screen.getByText("Cancelled: budget exhausted")).toHaveClass("text-destructive")
  })

  it("omits it otherwise", () => {
    render(<RunMetaLine run={RUN} projectName={undefined} />)
    expect(screen.queryByText("Cancelled: budget exhausted")).not.toBeInTheDocument()
  })
})

describe("RunMetaLine badges", () => {
  it("marks a nonzero exit code, a study run and missing telemetry", () => {
    render(
      <RunMetaLine
        run={{ ...RUN, exit_code: 1, study_id: "s1", telemetry_missing: true }}
        projectName={undefined}
      />,
    )
    expect(screen.getByText("exit 1")).toBeInTheDocument()
    expect(screen.getByText("Study")).toBeInTheDocument()
    expect(screen.getByText("no telemetry")).toBeInTheDocument()
  })

  it.each([
    { exit_code: 0, telemetry_missing: false },
    { exit_code: null, telemetry_missing: null },
  ])("marks nothing and links no chat on a clean run with %j", (clean) => {
    render(<RunMetaLine run={{ ...RUN, study_id: null, ...clean }} projectName={undefined} />)
    expect(screen.queryByText(/^exit /)).not.toBeInTheDocument()
    expect(screen.queryByText("Study")).not.toBeInTheDocument()
    expect(screen.queryByText("no telemetry")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /dispatched from chat/i })).not.toBeInTheDocument()
  })
})

describe("RunMetaLine pending badge", () => {
  it.each([
    { transfer: "rsync" as const, text: "files not fetched yet" },
    { transfer: "bucket" as const, text: "outputs not yet published" },
  ])("reads $text for a $transfer run", ({ transfer, text }) => {
    render(<RunMetaLine run={{ ...RUN, delivery: "pending", transfer }} projectName={undefined} />)
    expect(screen.getByText(text)).toBeInTheDocument()
  })
})

describe("RunMetaLine narrow widths", () => {
  it("is one truncating line, not a wrapping row", () => {
    const { container } = render(<RunMetaLine run={RUN} projectName={undefined} />)
    const line = container.firstElementChild as HTMLElement
    expect(line).toHaveClass("truncate")
    expect(line).not.toHaveClass("flex-wrap")
  })

  it("puts the full text in the title on hover, without separators doubled", () => {
    const { container } = render(<RunMetaLine run={RUN} projectName={undefined} />)
    const line = container.firstElementChild as HTMLElement
    fireEvent.mouseEnter(line)
    expect(line.title).toContain(RUN.workflow)
    expect(line.title).toContain(" · ")
    expect(line.title.startsWith("·")).toBe(false)
  })
})
