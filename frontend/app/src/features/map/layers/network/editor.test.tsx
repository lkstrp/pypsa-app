import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { MapSourcesResponse, SourceEntry } from "@/lib/api/types"
import { EMPTY_MAP_GEO } from "@/test/query-harness"
import { NetworkControls } from "./Controls"
import { EncodingChips, MoreEditor } from "./editor"
import { NONE } from "./model"
import { networkParams, type NetworkParams } from "./params"

/** A catalog entry; pass `component` for an attribute entry, omit it for a statistic. */
function entry(
  overrides: Partial<SourceEntry> & { name: string },
  component?: string,
): SourceEntry {
  const merged = {
    unit: null,
    dtype: "numeric" as const,
    signed: false,
    time_varying: false,
    location: "statistic" as const,
    aggregation: null,
    default: null,
    label: null,
    description: null,
    ...overrides,
  }
  return component === undefined
    ? { kind: "statistic", ref: `s:${merged.name}`, ...merged }
    : { kind: "attribute", ref: `a:${component}.${merged.name}`, ...merged }
}

const SOURCES: MapSourcesResponse = {
  statistics: {
    bus: [entry({ name: "optimal_capacity", label: "Optimal capacity" })],
    branch: [entry({ name: "transmission", time_varying: true })],
  },
  attributes: {
    Bus: [entry({ name: "v_nom" }, "Bus")],
    Line: [entry({ name: "s_nom" }, "Line")],
  },
}

/** Every picker channel off, so a test turns on only what it needs. */
const OFF: NetworkParams = networkParams.parse({
  size: NONE,
  busColor: NONE,
  width: NONE,
  branchColor: NONE,
})

const GEO = { ...EMPTY_MAP_GEO, carriers: ["AC"] }
const DATA = { geo: GEO, sources: SOURCES }
const UNSOLVED: MapSourcesResponse = {
  ...SOURCES,
  statistics: { ...SOURCES.statistics, branch: [] },
}

function setup(overrides: Partial<NetworkParams> = {}, data = DATA) {
  const params = { ...OFF, ...overrides }
  const onParams = vi.fn()
  return { params, onParams, props: { params, onParams, data } }
}

async function openMore() {
  await userEvent.click(screen.getByRole("button", { name: /More/ }))
}

describe("EncodingChips", () => {
  it("shows a channel's resolved label on its chip, joined with an en dash", () => {
    render(<EncodingChips {...setup({ size: "s:optimal_capacity" }).props} />)
    const chip = screen.getByRole("button", { name: /Size.*Optimal capacity/ })
    // An en dash, not a hyphen.
    expect(chip.textContent).toBe("Size – Optimal capacity")
  })

  it("shows an unlabeled chip when the channel is off", () => {
    render(<EncodingChips {...setup().props} />)
    expect(screen.getByRole("button", { name: "Size" }).textContent).toBe("Size")
  })

  it("picking a source from a chip's picker writes its ref to params and closes the chip popover", async () => {
    const { props, params, onParams } = setup()
    render(<EncodingChips {...props} />)

    await userEvent.click(screen.getByRole("button", { name: "Size" }))
    await userEvent.click(await screen.findByRole("option", { name: /v_nom/ }))

    expect(onParams).toHaveBeenCalledWith({ ...params, size: "a:Bus.v_nom" })
    await waitFor(() => expect(screen.queryByRole("listbox")).not.toBeInTheDocument())
  })

  it("picking None stores the none marker", async () => {
    const { props, params, onParams } = setup({ size: "s:optimal_capacity" })
    render(<EncodingChips {...props} />)
    await userEvent.click(screen.getByRole("button", { name: /Size/ }))
    await userEvent.click(await screen.findByRole("option", { name: "None" }))
    expect(onParams).toHaveBeenCalledWith({ ...params, size: NONE })
  })

  it("renders the Flow toggle pressed when flow is on, with no picker behind it", async () => {
    const { props, params, onParams } = setup()
    render(<EncodingChips {...props} />)
    const toggle = screen.getByRole("button", { name: "Flow" })
    expect(toggle).toHaveAttribute("aria-pressed", "true")
    await userEvent.click(toggle)
    expect(onParams).toHaveBeenCalledWith({ ...params, flow: false })
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument()
  })

  it("hides the Flow toggle when the network has no flows", () => {
    render(<EncodingChips {...setup({}, { geo: GEO, sources: UNSOLVED }).props} />)
    expect(screen.queryByRole("button", { name: "Flow" })).not.toBeInTheDocument()
  })

  it("renders the Size, Width and Flow chips only", () => {
    render(<EncodingChips {...setup().props} />)
    expect(screen.getByRole("button", { name: "Size" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Width" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Flow" })).toBeInTheDocument()
    expect(screen.getAllByRole("button")).toHaveLength(3)
  })
})

describe("NetworkControls", () => {
  it("groups the editor as Buses, Branches and Display", () => {
    render(<NetworkControls {...setup().props} />)
    const section = (title: string) =>
      within(screen.getByRole("heading", { name: title }).closest("section")!)
    expect(screen.getAllByRole("heading").map((h) => h.textContent)).toEqual([
      "Buses",
      "Branches",
      "Display",
    ])
    const buses = section("Buses")
    expect(buses.getByRole("button", { name: "Size" })).toBeInTheDocument()
    expect(buses.getByRole("switch", { name: /Per-carrier pies/ })).toBeInTheDocument()
    expect(buses.getByRole("switch", { name: /Split/ })).toBeInTheDocument()
    expect(buses.getByRole("button", { name: "Bus color" })).toBeInTheDocument()
    const branches = section("Branches")
    expect(branches.getByRole("button", { name: "Width" })).toBeInTheDocument()
    expect(branches.getByRole("button", { name: "Branch color" })).toBeInTheDocument()
    expect(branches.getByRole("switch", { name: /Flow arrows/ })).toBeInTheDocument()
    expect(section("Display").getByText("Glyph scale")).toBeInTheDocument()
  })

  it("lists the carrier among the buses and writes a pick to params", async () => {
    const { props, params, onParams } = setup(
      {},
      {
        geo: { ...GEO, carriers: ["AC", "gas"] },
        sources: SOURCES,
      },
    )
    render(<NetworkControls {...props} />)
    await userEvent.click(screen.getByRole("combobox"))
    await userEvent.click(await screen.findByRole("option", { name: "gas" }))
    expect(onParams).toHaveBeenCalledWith({ ...params, carrier: "gas" })
  })

  it("renders without data, with every picker unlabeled", () => {
    render(<NetworkControls params={OFF} onParams={vi.fn()} />)
    expect(screen.getByRole("button", { name: "Size" })).toBeInTheDocument()
    expect(screen.queryByRole("switch", { name: /Flow arrows/ })).not.toBeInTheDocument()
  })

  it("disables the pie switch when size resolves to an attribute source", () => {
    render(<NetworkControls {...setup({ size: "a:Bus.v_nom" }).props} />)
    expect(screen.getByRole("switch", { name: /Per-carrier pies/ })).toHaveAttribute(
      "data-disabled",
    )
  })

  it("enables the pie switch when size resolves to an active statistic", () => {
    render(<NetworkControls {...setup({ size: "s:optimal_capacity" }).props} />)
    expect(screen.getByRole("switch", { name: /Per-carrier pies/ })).not.toHaveAttribute(
      "data-disabled",
    )
  })

  it("disables the split switch when size resolves to an unsigned source", () => {
    render(<NetworkControls {...setup({ size: "s:optimal_capacity" }).props} />)
    expect(screen.getByRole("switch", { name: /Split/ })).toHaveAttribute("data-disabled")
  })

  it("explains a disabled split switch on hover and dims its label", async () => {
    render(<NetworkControls {...setup({ size: "s:optimal_capacity" }).props} />)
    const row = screen.getByRole("switch", { name: /Split/ }).closest("label")!
    expect(within(row).getByText("Split +/-")).toHaveClass("opacity-50")
    await userEvent.hover(row)
    expect(
      await screen.findByText(/needs a size source with positive and negative values/i),
    ).toBeInTheDocument()
  })

  it("enables the split switch when size resolves to a signed source", () => {
    const signed: MapSourcesResponse = {
      ...SOURCES,
      statistics: { ...SOURCES.statistics, bus: [entry({ name: "p", signed: true })] },
    }
    render(<NetworkControls {...setup({ size: "s:p" }, { geo: GEO, sources: signed }).props} />)
    expect(screen.getByRole("switch", { name: /Split/ })).not.toHaveAttribute("data-disabled")
  })

  it("shows a Flow arrows switch instead of a Flow picker and toggles flow", async () => {
    const { props, params, onParams } = setup()
    render(<NetworkControls {...props} />)
    expect(screen.queryByRole("button", { name: /^Flow/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("switch", { name: /Flow arrows/ }))
    expect(onParams).toHaveBeenCalledWith({ ...params, flow: false })
  })

  it("has no Flow arrows switch when the network has no flows", () => {
    render(<NetworkControls {...setup({}, { geo: GEO, sources: UNSOLVED }).props} />)
    expect(screen.queryByRole("switch", { name: /Flow arrows/ })).not.toBeInTheDocument()
  })

  it("picking a source for the Bus color row writes busColor", async () => {
    const { props, params, onParams } = setup()
    render(<NetworkControls {...props} />)
    await userEvent.click(screen.getByRole("button", { name: "Bus color" }))
    await userEvent.click(await screen.findByRole("option", { name: /Optimal capacity/ }))
    expect(onParams).toHaveBeenCalledWith({ ...params, busColor: "s:optimal_capacity" })
  })

  it("picking a source for the Branch color row writes branchColor", async () => {
    const { props, params, onParams } = setup()
    render(<NetworkControls {...props} />)
    await userEvent.click(screen.getByRole("button", { name: "Branch color" }))
    await userEvent.click(await screen.findByRole("option", { name: /transmission/ }))
    expect(onParams).toHaveBeenCalledWith({ ...params, branchColor: "s:transmission" })
  })

  it("picking a source for the Width row writes width", async () => {
    const { props, params, onParams } = setup()
    render(<NetworkControls {...props} />)
    await userEvent.click(screen.getByRole("button", { name: "Width" }))
    await userEvent.click(await screen.findByRole("option", { name: /s_nom/ }))
    expect(onParams).toHaveBeenCalledWith({ ...params, width: "a:Line.s_nom" })
  })

  it("shows no colormap select when the colour channels are off", () => {
    render(<NetworkControls {...setup().props} />)
    expect(screen.queryByRole("combobox", { name: /colormap/i })).not.toBeInTheDocument()
  })

  it("shows the bus colormap once the channel is active and picking one writes busCmap", async () => {
    const { props, params, onParams } = setup({ busColor: "s:optimal_capacity", busCmap: "magma" })
    render(<NetworkControls {...props} />)
    const select = screen.getByRole("combobox", { name: /bus color colormap/i })
    expect(select).toHaveTextContent("Magma")
    await userEvent.click(select)
    await userEvent.click(await screen.findByRole("option", { name: "Plasma" }))
    expect(onParams).toHaveBeenCalledWith({ ...params, busCmap: "plasma" })
  })

  it("picking a branch colormap writes branchCmap", async () => {
    const { props, params, onParams } = setup({ branchColor: "s:transmission" })
    render(<NetworkControls {...props} />)
    await userEvent.click(screen.getByRole("combobox", { name: /branch color colormap/i }))
    await userEvent.click(await screen.findByRole("option", { name: "Inferno" }))
    expect(onParams).toHaveBeenCalledWith({ ...params, branchCmap: "inferno" })
  })

  it("toggling the pie switch writes pie", async () => {
    const { props, params, onParams } = setup({ size: "s:optimal_capacity", pie: false })
    render(<NetworkControls {...props} />)
    await userEvent.click(screen.getByRole("switch", { name: /Per-carrier pies/ }))
    expect(onParams).toHaveBeenCalledWith({ ...params, pie: true })
  })

  it("shows the ×0.25 floor scale without rounding up to ×0.3", () => {
    render(<NetworkControls {...setup({ scale: 0.25 }).props} />)
    expect(screen.getByText("×0.25")).toBeInTheDocument()
  })

  it("sets the switch rows flush with the section's left edge", () => {
    render(<NetworkControls {...setup().props} />)
    const row = screen.getByRole("switch", { name: /Split/ }).closest("label")!
    expect(row.className).not.toMatch(/\bpl-/)
  })

  it("committing the scale slider writes scale", async () => {
    const { props, params, onParams } = setup()
    render(<NetworkControls {...props} />)
    const slider = await screen.findByRole("slider")
    slider.focus()
    await userEvent.keyboard("{ArrowRight}")
    await waitFor(() => expect(onParams).toHaveBeenCalledWith({ ...params, scale: 2 ** 0.05 }))
  })

  it("Reset restores the scale to 1", async () => {
    const { props, params, onParams } = setup({ scale: 2 })
    render(<NetworkControls {...props} />)
    await userEvent.click(screen.getByRole("button", { name: "Reset" }))
    expect(onParams).toHaveBeenCalledWith({ ...params, scale: 1 })
  })
})

describe("MoreEditor", () => {
  it("mounts the network controls in its popover", async () => {
    render(<MoreEditor {...setup().props} />)
    await openMore()
    expect(screen.getByRole("heading", { name: "Branches" })).toBeInTheDocument()
  })

  it("the popover stays mounted after an outside pointer press and after Escape, and unmounts from its X", async () => {
    render(<MoreEditor {...setup().props} />)
    await openMore()
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await userEvent.click(document.body)
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await userEvent.keyboard("{Escape}")
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByText("Glyph scale")).not.toBeInTheDocument())
  })

  it("the trigger itself still closes the popover", async () => {
    render(<MoreEditor {...setup().props} />)
    await openMore()
    expect(screen.getByText("Glyph scale")).toBeInTheDocument()

    await openMore()
    await waitFor(() => expect(screen.queryByText("Glyph scale")).not.toBeInTheDocument())
  })
})
