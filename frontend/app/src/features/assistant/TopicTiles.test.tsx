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
    const { rerender } = render(<TopicTiles topics={topics} picked={null} onPick={onPick} />)
    fireEvent.click(screen.getByRole("button", { name: "E-fuels" }))
    expect(onPick).toHaveBeenCalledWith("e-fuels")
    rerender(<TopicTiles topics={topics} picked="e-fuels" onPick={onPick} />)
    const chip = screen.getByRole("button", { name: "E-fuels" })
    expect(chip).toHaveAttribute("aria-pressed", "true")
    fireEvent.click(chip)
    expect(onPick).toHaveBeenLastCalledWith(null)
  })

  it("ignores clicks when disabled", () => {
    const onPick = vi.fn()
    render(<TopicTiles topics={topics} picked={null} onPick={onPick} disabled />)
    fireEvent.click(screen.getByRole("button", { name: "Storage" }))
    expect(onPick).not.toHaveBeenCalled()
  })
})
