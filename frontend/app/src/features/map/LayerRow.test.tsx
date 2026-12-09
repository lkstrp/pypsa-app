import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { LayerRow } from "./LayerRow"
import type { LayerRow as Row } from "./model"

function renderRow(note?: string) {
  const row = { entryId: "a", title: "Network", hidden: false, opacity: 1, note } as unknown as Row
  return render(
    <TooltipProvider>
      <ul>
        <LayerRow row={row} onOpacity={() => {}} />
      </ul>
    </TooltipProvider>,
  )
}

describe("LayerRow note", () => {
  it("shows a muted icon instead of dimming the title", () => {
    renderRow("Not on the clock's time")
    const title = screen.getByRole("button", { name: /Network/ })
    expect(title).not.toHaveClass("opacity-60")
    expect(title.querySelector("svg[aria-hidden='true']")).not.toBeNull()
  })

  it("shows no icon without a note", () => {
    renderRow()
    expect(screen.getByRole("button", { name: /Network/ }).querySelector("svg")).toBeNull()
  })
})
