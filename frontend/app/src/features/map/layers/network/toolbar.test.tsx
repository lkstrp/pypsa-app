/**
 * The map toolbar: carrier select, encoding chips + More, and the selection
 * badge. Plain props in (no query behind it any more), so a pure render test
 * suffices - same seam as editor.test.tsx.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { MapGeoResponse, MapSourcesResponse, SourceEntry } from "@/lib/api/types"
import { EMPTY_MAP_GEO } from "@/test/query-harness"
import { networkParams } from "./params"
import { NetworkToolbar } from "./toolbar"

const GEO: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  carriers: ["AC", "gas"],
}

const transmission: SourceEntry = {
  kind: "statistic",
  ref: "s:transmission",
  name: "transmission",
  unit: "MW",
  dtype: "numeric",
  signed: true,
  time_varying: true,
  location: "statistic",
  aggregation: null,
  default: null,
  label: null,
  description: null,
}

const SOLVED: MapSourcesResponse = {
  statistics: { bus: [], branch: [transmission] },
  attributes: {},
}
const UNSOLVED: MapSourcesResponse = { statistics: { bus: [], branch: [] }, attributes: {} }

function renderToolbar(
  overrides: Partial<React.ComponentProps<typeof NetworkToolbar>> & { carriers?: string[] } = {},
) {
  const { carriers = GEO.carriers, ...rest } = overrides
  const onParams = vi.fn()
  const onClearSelection = vi.fn()
  const utils = render(
    <NetworkToolbar
      params={networkParams.parse({})}
      onParams={onParams}
      data={{ geo: { ...GEO, carriers }, sources: SOLVED }}
      selectionCount={0}
      onClearSelection={onClearSelection}
      {...rest}
    />,
  )
  return { onParams, onClearSelection, ...utils }
}

describe("NetworkToolbar", () => {
  it("renders carrier options by name only", async () => {
    renderToolbar()
    await userEvent.click(screen.getByRole("combobox"))
    expect(await screen.findByRole("option", { name: "AC" })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: "gas" })).toBeInTheDocument()
  })

  it("shows a single carrier as text, not a select", () => {
    renderToolbar({ carriers: ["AC"] })
    expect(screen.getByText("AC")).toBeInTheDocument()
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument()
  })

  it("shows the resolved carrier on the trigger", () => {
    renderToolbar({ params: networkParams.parse({ carrier: "AC" }) })
    expect(screen.getByRole("combobox")).toHaveTextContent("AC")
    expect(screen.queryByText("Select carrier")).not.toBeInTheDocument()
  })

  it("picking a carrier writes it to params", async () => {
    const { onParams } = renderToolbar()
    await userEvent.click(screen.getByRole("combobox"))
    await userEvent.click(await screen.findByRole("option", { name: /gas/ }))
    expect(onParams).toHaveBeenCalledWith({ ...networkParams.parse({}), carrier: "gas" })
  })

  it("shows the carrier picker from the geography alone, before the sources arrive", () => {
    renderToolbar({ data: { geo: GEO } })
    expect(screen.getByRole("combobox")).toBeInTheDocument()
  })

  it("shows the carrier picker once with the More popover open", async () => {
    renderToolbar()
    await userEvent.click(screen.getByRole("button", { name: /More/ }))
    expect(await screen.findByText("Encoding")).toBeInTheDocument()
    expect(screen.getAllByText("Carrier")).toHaveLength(1)
    expect(screen.getAllByRole("combobox")).toHaveLength(1)
  })

  it("ties the Carrier label to the select trigger", () => {
    renderToolbar()
    expect(screen.getByRole("combobox", { name: "Carrier" })).toBeInTheDocument()
  })

  it("leaves the Carrier label unbound when a single carrier shows as plain text", () => {
    renderToolbar({ data: { geo: { ...GEO, carriers: ["AC"] } } })
    expect(screen.getByText("AC")).toBeInTheDocument()
    expect(screen.getByText("Carrier")).not.toHaveAttribute("for")
  })

  it("renders no preset select - only the carrier combobox", () => {
    renderToolbar()
    expect(screen.getAllByRole("combobox")).toHaveLength(1)
    expect(screen.queryByText("Preset")).not.toBeInTheDocument()
  })

  it("shows no unsolved-network banner", () => {
    renderToolbar()
    expect(screen.queryByText(/No results yet/)).not.toBeInTheDocument()
  })

  it("renders the Size and Width chips, the Flow toggle and the More button", () => {
    renderToolbar()
    expect(screen.getByRole("button", { name: "Size" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Width" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Flow" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /More/ })).toBeInTheDocument()
  })

  it("renders no Flow toggle when the network has no flows", () => {
    renderToolbar({ data: { geo: { ...GEO }, sources: UNSOLVED } })
    expect(screen.queryByRole("button", { name: "Flow" })).not.toBeInTheDocument()
  })

  it("shows the selection badge and clears it", async () => {
    const { onClearSelection } = renderToolbar({ selectionCount: 2 })
    expect(screen.getByText("2 selected")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }))
    expect(onClearSelection).toHaveBeenCalled()
  })

  it("renders trailing hosts' controls after the badge", () => {
    renderToolbar({ trailing: <button type="button">Open as map</button> })
    expect(screen.getByRole("button", { name: "Open as map" })).toBeInTheDocument()
  })

  it("hides the selection badge when nothing is selected", () => {
    renderToolbar({ selectionCount: 0 })
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
  })
})
