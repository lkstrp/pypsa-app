import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { TopicTiles } from "./TopicTiles"

const topics: components["schemas"]["TopicTile"][] = [
  { id: "e-fuels", title: "E-fuels", question: "Where do e-fuels pay off?" },
  { id: "storage-dispatch", title: "Storage", question: "How should storage dispatch?" },
]

describe("TopicTiles", () => {
  it("picks a topic on click and clears it on a second click", () => {
    const onPick = vi.fn()
    const { rerender } = render(
      <TopicTiles topics={topics} picked={null} onPick={onPick} tone="ground" />,
    )
    fireEvent.click(screen.getByRole("button", { name: "E-fuels" }))
    expect(onPick).toHaveBeenCalledWith("e-fuels")
    rerender(<TopicTiles topics={topics} picked="e-fuels" onPick={onPick} tone="ground" />)
    fireEvent.click(screen.getByRole("button", { name: "E-fuels" }))
    expect(onPick).toHaveBeenLastCalledWith(null)
  })

  it("marks only the picked tile as pressed", () => {
    render(<TopicTiles topics={topics} picked="e-fuels" onPick={vi.fn()} tone="pane" />)
    expect(screen.getByRole("button", { name: "E-fuels" })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: "Storage" })).toHaveAttribute("aria-pressed", "false")
  })

  it("disables every tile when disabled", () => {
    const onPick = vi.fn()
    render(<TopicTiles topics={topics} picked={null} onPick={onPick} disabled tone="ground" />)
    for (const tile of screen.getAllByRole("button")) expect(tile).toBeDisabled()
    fireEvent.click(screen.getByRole("button", { name: "Storage" }))
    expect(onPick).not.toHaveBeenCalled()
  })

  it("shows each topic question as the tooltip", () => {
    render(<TopicTiles topics={topics} picked={null} onPick={vi.fn()} tone="ground" />)
    expect(screen.getByRole("button", { name: "E-fuels" })).toHaveAttribute(
      "title",
      "Where do e-fuels pay off?",
    )
    expect(screen.getByRole("button", { name: "Storage" })).toHaveAttribute(
      "title",
      "How should storage dispatch?",
    )
  })

  it("renders nothing without topics", () => {
    const { container } = render(
      <TopicTiles topics={[]} picked={null} onPick={vi.fn()} tone="ground" />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it("renders compact chips in the chips layout, still toggling aria-pressed", () => {
    const onPick = vi.fn()
    render(
      <TopicTiles topics={topics} picked="e-fuels" onPick={onPick} tone="ground" layout="chips" />,
    )
    const chip = screen.getByRole("button", { name: "E-fuels" })
    expect(chip).toHaveAttribute("aria-pressed", "true")
    fireEvent.click(screen.getByRole("button", { name: "Storage" }))
    expect(onPick).toHaveBeenCalledWith("storage-dispatch")
  })
})
