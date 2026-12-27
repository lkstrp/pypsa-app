import { screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { TableDefinition, TableRenderResponse } from "@/lib/api/types"
import { renderApp, stubFetch } from "@/test/query-harness"
import { TableView } from "."

const PROJECT = "44444444-4444-4444-8444-444444444444"
const RENDER = "/api/v1/tables/render"
const DEFINITION: TableDefinition = {
  source: "statistics",
  networks: ["a.record"],
  query: { metric: "optimal_capacity", drop_zero: true, storage: false, weighting: "load" },
}

const table = (over: Partial<TableRenderResponse> = {}): TableRenderResponse => ({
  title: "Capacity",
  columns: [
    { name: "carrier", numeric: false },
    { name: "value", numeric: true },
  ],
  rows: [
    ["wind", 1234.5],
    ["solar", null],
  ],
  total_rows: 2,
  unit: "MW",
  notes: ["Lines are left out."],
  networks: [{ id: "a.record", name: "a" }],
  ...over,
})

function mount(
  body: unknown,
  status = 200,
  onData?: (data: TableRenderResponse | null) => void,
  definition = DEFINITION,
) {
  const http = stubFetch()
  http.route(RENDER, body, status)
  renderApp(<TableView projectId={PROJECT} definition={definition} onData={onData} />, {
    stub: http,
  })
  return http
}

describe("TableView", () => {
  it("draws every column, the row and column count, the unit and the notes", async () => {
    const onData = vi.fn()
    mount(table(), 200, onData)

    expect(await screen.findByRole("columnheader", { name: "carrier" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "value" })).toBeInTheDocument()
    expect(screen.getByRole("cell", { name: "1,234.5" })).toBeInTheDocument()
    expect(screen.getByText("2 rows, 2 columns · MW · Lines are left out.")).toBeInTheDocument()
    expect(onData).toHaveBeenLastCalledWith(table())
  })

  it.each([
    ["by its name", ["Base", "High"], ["Base", "High"]],
    ["by its path where names repeat", ["Base", "Base"], ["a.record", "b.record"]],
  ])("labels a network %s", async (_, names, shown) => {
    const onData = vi.fn()
    mount(
      table({
        columns: [
          { name: "network", numeric: false },
          { name: "value", numeric: true },
        ],
        rows: [
          ["a.record", 1],
          ["b.record", 2],
        ],
        networks: [
          { id: "a.record", name: names[0] },
          { id: "b.record", name: names[1] },
        ],
      }),
      200,
      onData,
    )

    expect(await screen.findByRole("cell", { name: shown[0] })).toBeInTheDocument()
    expect(screen.getByRole("cell", { name: shown[1] })).toBeInTheDocument()
    expect(onData.mock.lastCall![0].rows).toEqual([
      [shown[0], 1],
      [shown[1], 2],
    ])
    expect(onData.mock.lastCall![0].networks.map((n: { name: string }) => n.name)).toEqual(shown)
  })

  it("shows a file table's numbers as the file holds them", async () => {
    mount(
      table({
        columns: [
          { name: "year", numeric: true },
          { name: "cost", numeric: true },
        ],
        rows: [[2024, 1429.8]],
        total_rows: 1,
      }),
      200,
      undefined,
      { source: "table", files: ["inputs/costs.csv"], query: { reduce: {} } },
    )

    expect(await screen.findByRole("cell", { name: "2024" })).toHaveClass(
      "text-right",
      "tabular-nums",
    )
    expect(screen.getByRole("cell", { name: "1429.8" })).toBeInTheDocument()
  })

  it("shows a statistic's investment periods as years", async () => {
    mount(
      table({
        columns: [
          { name: "period", numeric: true },
          { name: "optimal_capacity", numeric: true },
        ],
        rows: [[2030, 1234.5]],
      }),
    )

    expect(await screen.findByRole("cell", { name: "2030" })).toBeInTheDocument()
    expect(screen.getByRole("cell", { name: "1,234.5" })).toBeInTheDocument()
  })

  it("keeps a statistic's close large values apart", async () => {
    mount(
      table({
        rows: [
          ["wind", 1234567.8],
          ["solar", 1231999.9],
          ["hydro", 123456789012.34],
        ],
      }),
    )

    expect(await screen.findByRole("cell", { name: "1,234,567.8" })).toBeInTheDocument()
    expect(screen.getByRole("cell", { name: "1,231,999.9" })).toBeInTheDocument()
    expect(screen.getByRole("cell", { name: "123,456,789,012.34" })).toBeInTheDocument()
  })

  it("says how many rows of the total it shows over the bound", async () => {
    mount(table({ rows: Array.from({ length: 1000 }, (_, i) => [`c${i}`, i]), total_rows: 1240 }))

    expect(
      await screen.findByText(/^First 1,000 of 1,240 rows, 2 columns · MW/),
    ).toBeInTheDocument()
  })

  it("right-aligns the cells of a numeric column only", async () => {
    mount(table())

    expect(await screen.findByRole("cell", { name: "1,234.5" })).toHaveClass(
      "text-right",
      "tabular-nums",
    )
    expect(screen.getByRole("columnheader", { name: "value" })).toHaveClass("text-right")
    expect(screen.getByRole("cell", { name: "wind" })).not.toHaveClass("text-right")
  })

  it("shows the empty state for no rows", async () => {
    mount(table({ rows: [], total_rows: 0 }))

    expect(await screen.findByText("No rows.")).toBeInTheDocument()
    expect(screen.queryByRole("table")).toBeNull()
  })

  it("shows the server's refusal", async () => {
    mount({ detail: "a.record is no record in this project" }, 404)

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "a.record is no record in this project",
    )
  })

  it("shows a file state in the frame", async () => {
    mount({ detail: "live", state: "live", path: "inputs/costs.csv" }, 409)

    expect(await screen.findByRole("status")).toHaveTextContent(
      "A run is live; inputs/costs.csv is not settled",
    )
  })
})
