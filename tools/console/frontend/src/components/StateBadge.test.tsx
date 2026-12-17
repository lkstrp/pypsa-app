import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { StateBadge } from "./StateBadge"

describe("StateBadge", () => {
  it("shows a human label for each state", () => {
    render(<StateBadge state="finished" />)
    expect(screen.getByText("Finished")).toBeInTheDocument()
  })

  it("uses a different variant per state", () => {
    render(
      <>
        <StateBadge state="running" />
        <StateBadge state="failed" />
      </>,
    )
    expect(screen.getByText("Running").className).toContain("text-info")
    expect(screen.getByText("Failed").className).toContain("text-destructive")
  })

  it("falls back to the raw word for an unknown state", () => {
    render(<StateBadge state="odd" />)
    expect(screen.getByText("odd")).toBeInTheDocument()
  })
})
