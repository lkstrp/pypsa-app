import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { LayerRow } from "./LayerRow"
import type { LayerRowModel } from "./model"

function renderRow(extra: Partial<LayerRowModel> = {}) {
  const row = {
    id: "a",
    name: "Network",
    type: "network",
    hidden: false,
    status: "ok",
    ...extra,
  } as LayerRowModel
  return render(
    <TooltipProvider>
      <ul>
        <LayerRow row={row} selected={false} onSelect={() => {}} />
      </ul>
    </TooltipProvider>,
  )
}

describe("LayerRow clock note", () => {
  it("shows the note as the row's status mark", () => {
    renderRow({ note: "No data at Jan, showing Feb" })
    expect(screen.getByRole("img", { name: "No data at Jan, showing Feb" })).toBeInTheDocument()
  })

  it("lets a missing source win over the note", () => {
    renderRow({ status: "missing", note: "No data at Jan, showing Feb" })
    expect(screen.getByRole("img", { name: "Source missing" })).toBeInTheDocument()
    expect(screen.queryByRole("img", { name: /No data/ })).toBeNull()
  })

  it("shows a layer's state text, such as a failed render, as its status mark", () => {
    renderRow({ stateText: "Unknown column 'p_nom'" })
    expect(screen.getByRole("img", { name: "Unknown column 'p_nom'" })).toBeInTheDocument()
  })

  it("shows no mark without a note or status", () => {
    renderRow()
    expect(screen.queryByRole("img")).toBeNull()
  })
})

describe("LayerRow type icon", () => {
  it.each(["constructor", "__proto__"])("draws the default icon for the type %s", (type) => {
    const { container } = renderRow({ type })
    expect(container.querySelector("svg.lucide-shapes")).not.toBeNull()
  })
})
