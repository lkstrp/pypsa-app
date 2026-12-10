/** The network type's Legend, Hover and Inspector over a real built layer. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { MapGeoResponse, MapSourcesResponse, SourceValuesResponse } from "@/lib/api/types"
import type { LayerTime, LayerView } from "../contract"
import { networkParams, type NetworkParams } from "./params"
import { networkType, type NetworkData } from "./type"

const geo: MapGeoResponse = {
  version: "v1",
  carrier: "AC",
  carriers: ["AC"],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["Bus A", "Bus B"],
    bus: ["A", "B"],
    x: [0, 10],
    y: [0, 0],
    country: ["DE", null],
    v_nom: [380, null],
  },
  edges: {
    name: ["L_AB"],
    component: ["Line"],
    carrier: [null],
    loc0: ["Bus A"],
    loc1: ["Bus B"],
    x0: [0],
    y0: [0],
    x1: [10],
    y1: [0],
    length: [10],
    geometry: [null],
  },
}

const sources: MapSourcesResponse = {
  statistics: {
    bus: [
      {
        kind: "statistic",
        ref: "s:optimal_capacity",
        name: "optimal_capacity",
        unit: "MW",
        dtype: "numeric",
        signed: false,
        time_varying: false,
        location: "statistic",
        aggregation: null,
        default: null,
        label: "Supply",
        description: null,
      },
    ],
    branch: [],
  },
  attributes: {},
}

const data: NetworkData = {
  geo,
  sources,
  snapshots: {
    datetime: false,
    horizon: { count: 1, start: "0", end: "1" },
    offered: ["all"],
    snapshots: ["0"],
    steps: {},
  },
  carriers: { colorFor: () => "#112233", nameFor: (c) => c.toUpperCase() },
  query: { projectId: "p", path: "n.nc", version: null, carrier: "AC" },
}

const values: SourceValuesResponse = {
  carrier: ["wind", "wind"],
  component: null,
  members: ["A", "B"],
  signed: false,
  steps: null,
  time_varying: false,
  unit: "MW",
  values: [[5, 1]],
}

function viewOf(
  overrides: Partial<LayerView<NetworkParams, NetworkData, SourceValuesResponse>> = {},
  params: NetworkParams = networkParams.parse({}),
): LayerView<NetworkParams, NetworkData, SourceValuesResponse> {
  const selection = overrides.selection ?? []
  const time = overrides.time ?? null
  const built = networkType.build(data, params, {
    isDark: false,
    time,
    selection,
    viewBounds: null,
    frames: [values],
  })
  return {
    instance: {
      id: "a",
      type: "network",
      source: { kind: "network", path: "n.nc" },
      params,
      visible: true,
    },
    title: "Net layer",
    data,
    frames: [values],
    params,
    built,
    time,
    selection,
    onParams: vi.fn(),
    ...overrides,
  }
}

const inexact: LayerTime = {
  request: { step: "all", window: null },
  shown: 0,
  exact: false,
  label: "2020-01-02",
}

describe("networkType.Legend", () => {
  it("toggles a carrier into hiddenCarriers through onParams", async () => {
    const view = viewOf()
    const Legend = networkType.Legend!
    render(<Legend {...view} />)
    await userEvent.click(screen.getByRole("button", { name: "WIND" }))
    expect(view.onParams).toHaveBeenCalledWith({ ...view.params, hiddenCarriers: ["wind"] })
  })

  it("shows a hidden carrier again when toggled back", async () => {
    const params = networkParams.parse({ hiddenCarriers: ["wind"] })
    const view = viewOf({}, params)
    const Legend = networkType.Legend!
    render(<Legend {...view} />)
    await userEvent.click(screen.getByRole("button", { name: "WIND" }))
    expect(view.onParams).toHaveBeenCalledWith({ ...params, hiddenCarriers: [] })
  })

  it("names the shown snapshot only while the time is inexact", () => {
    const Legend = networkType.Legend!
    const { rerender } = render(<Legend {...viewOf()} />)
    expect(screen.queryByText(/showing/)).toBeNull()
    rerender(<Legend {...viewOf({ time: inexact })} />)
    expect(screen.getByText("showing 2020-01-02")).toBeInTheDocument()
  })
})

describe("networkType.Inspector", () => {
  const handlers = { onSelection: vi.fn(), onShowInTables: vi.fn() }

  it("names the owning layer and the bus", () => {
    const Inspector = networkType.Inspector!
    render(<Inspector {...viewOf({ selection: ["bus:Bus A"] })} {...handlers} />)
    expect(screen.getByText("Net layer")).toBeInTheDocument()
    expect(screen.getByText("Bus A")).toBeInTheDocument()
  })

  it("shows the showing note while the time is inexact", () => {
    const Inspector = networkType.Inspector!
    render(<Inspector {...viewOf({ selection: ["bus:Bus A"], time: inexact })} {...handlers} />)
    expect(screen.getByText("showing 2020-01-02")).toBeInTheDocument()
  })

  it("clears the selection from the close button and drills a set down to one bus", async () => {
    const onSelection = vi.fn()
    const Inspector = networkType.Inspector!
    render(
      <Inspector
        {...viewOf({ selection: ["bus:Bus A", "bus:Bus B"] })}
        {...handlers}
        onSelection={onSelection}
      />,
    )
    await userEvent.click(screen.getByRole("button", { name: "Bus B" }))
    expect(onSelection).toHaveBeenCalledWith(["bus:Bus B"])
    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(onSelection).toHaveBeenCalledWith([])
  })

  it("renders a selected branch and jumps to its table row", async () => {
    const onShowInTables = vi.fn()
    const Inspector = networkType.Inspector!
    render(
      <Inspector
        {...viewOf({ selection: ["branch:Line:L_AB"] })}
        {...handlers}
        onShowInTables={onShowInTables}
      />,
    )
    expect(screen.getByText("L_AB")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /table/i }))
    expect(onShowInTables).toHaveBeenCalledWith("Line", "L_AB")
  })
})

describe("networkType.Hover", () => {
  it("shows a bus's name and carrier breakdown", () => {
    const view = viewOf()
    const Hover = networkType.Hover!
    render(<Hover {...view} hover={{ kind: "bus", name: "Bus A", index: 0 }} />)
    expect(screen.getByText("Bus A")).toBeInTheDocument()
    expect(screen.getByText("WIND")).toBeInTheDocument()
  })

  it("shows an edge's endpoints", () => {
    const Hover = networkType.Hover!
    render(<Hover {...viewOf()} hover={{ kind: "edge", name: "L_AB", index: 0 }} />)
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
  })
})
