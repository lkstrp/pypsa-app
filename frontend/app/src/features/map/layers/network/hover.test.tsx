import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { MapGeoResponse } from "@/lib/api/types"
import { BusCard, EdgeCard } from "./hover"
import type { BusTable } from "./tables"

const geo: MapGeoResponse = {
  version: "v1",
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: {
    name: ["Bus A"],
    bus: ["A"],
    x: [0],
    y: [0],
    country: [null],
    v_nom: [null],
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

const busTable: BusTable = {
  bus: ["A", "A", "A", "A", "A", "A", "A"],
  carrier: ["wind", "solar", "gas", "coal", "hydro", "battery", "oil"],
  value: [700, 600, 500, 400, 300, 200, 100],
}

const colorFor = (c: string) => `color-${c}`
const nameFor = (c: string) => c.toUpperCase()

describe("hover cards", () => {
  it("renders a bus target's name and up to 6 signed breakdown rows with formatted values", () => {
    render(
      <BusCard
        index={0}
        geo={geo}
        busTable={busTable}
        unit="MW"
        colorFor={colorFor}
        nameFor={nameFor}
      />,
    )
    expect(screen.getByText("Bus A")).toBeInTheDocument()
    // 7 carriers in the fixture, capped to 6 rows
    expect(screen.getAllByText(/^\d+(\.\d+)? MW$/)).toHaveLength(6)
    expect(screen.getByText("WIND")).toBeInTheDocument()
    expect(screen.getByText("700 MW")).toBeInTheDocument()
    expect(screen.queryByText("OIL")).not.toBeInTheDocument()
  })

  it("renders an edge target's name, endpoints and width value", () => {
    render(
      <EdgeCard
        index={0}
        geo={geo}
        branchVals={[42]}
        branchUnit="MW"
        flowVals={null}
        flowUnit="MW"
      />,
    )
    expect(screen.getByText("L_AB")).toBeInTheDocument()
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.getByText("42 MW")).toBeInTheDocument()
  })

  it("renders a dash for an edge with no matching branch value, without recomputing the join", () => {
    render(
      <EdgeCard
        index={0}
        geo={geo}
        branchVals={[null]}
        branchUnit="MW"
        flowVals={null}
        flowUnit="MW"
      />,
    )
    expect(screen.getByText("–")).toBeInTheDocument()
  })

  it("omits the width line entirely when branchVals is null (width channel off), unlike a present-but-null value", () => {
    render(
      <EdgeCard
        index={0}
        geo={geo}
        branchVals={null}
        branchUnit="MW"
        flowVals={null}
        flowUnit="MW"
      />,
    )
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.queryByText("–")).not.toBeInTheDocument()
    expect(screen.queryByText(/MW$/)).not.toBeInTheDocument()
  })

  it("shows the width value without a flow line when flowVals is null", () => {
    render(
      <EdgeCard
        index={0}
        geo={geo}
        branchVals={[42]}
        branchUnit="MW"
        flowVals={null}
        flowUnit="MW"
      />,
    )
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.getByText("42 MW")).toBeInTheDocument()
    // Only the width value renders - no separate flow line.
    expect(screen.getAllByText(/MW$/)).toHaveLength(1)
  })

  it("shows loc0 -> loc1 and a flow line for a positive flow", () => {
    render(
      <EdgeCard
        index={0}
        geo={geo}
        branchVals={[42]}
        branchUnit="MW"
        flowVals={[7]}
        flowUnit="MW"
      />,
    )
    expect(screen.getByText("Bus A → Bus B")).toBeInTheDocument()
    expect(screen.getByText("42 MW")).toBeInTheDocument()
    expect(screen.getByText("7 MW")).toBeInTheDocument()
  })

  it("flips to loc1 -> loc0 and shows the absolute value for a negative flow", () => {
    render(
      <EdgeCard
        index={0}
        geo={geo}
        branchVals={[42]}
        branchUnit="MW"
        flowVals={[-7]}
        flowUnit="MW"
      />,
    )
    expect(screen.getByText("Bus B → Bus A")).toBeInTheDocument()
    expect(screen.getByText("7 MW")).toBeInTheDocument()
  })
})
