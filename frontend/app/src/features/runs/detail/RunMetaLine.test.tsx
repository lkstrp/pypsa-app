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
