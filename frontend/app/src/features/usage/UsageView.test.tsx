/** UsageView: the shared layout of the admin tab and the settings section. */
import { screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch } from "@/test/query-harness"
import { currentUtcMonth } from "./month"
import { UsageView } from "./UsageView"
import "@/test/jsdom-shims"

vi.mock("@/components/chart", () => ({
  EChart: () => <div data-testid="usage-chart" />,
}))

const month = currentUtcMonth()
const daily = [{ day: `${month}-01`, meter: "llm" as const, amount: 1_000_000, quantity: 10 }]

beforeEach(() => {
  stubFetch()
})

const base = {
  month,
  firstMonth: month,
  onMonthChange: () => {},
  daily,
  currency: "EUR",
  priced: true,
}

describe("UsageView", () => {
  it("renders one tile per entry with its value", () => {
    renderApp(
      <UsageView
        {...base}
        tiles={[
          { label: "Spent, all users", value: "214.60 EUR" },
          { label: "Outstanding credit", value: "385.40 EUR" },
        ]}
      />,
    )
    expect(screen.getByText("Spent, all users")).toBeInTheDocument()
    expect(screen.getByText("214.60 EUR")).toBeInTheDocument()
    expect(screen.getByText("Outstanding credit")).toBeInTheDocument()
    expect(screen.getByText("385.40 EUR")).toBeInTheDocument()
    expect(screen.getByTestId("usage-chart")).toBeInTheDocument()
  })

  it("shows the total, the summary and the children", () => {
    renderApp(
      <UsageView {...base} total="41.80 EUR" summary="Balance 58.20 EUR">
        <p>table slot</p>
      </UsageView>,
    )
    expect(screen.getByText("41.80 EUR")).toBeInTheDocument()
    expect(screen.getByText("Balance 58.20 EUR")).toBeInTheDocument()
    expect(screen.getByText("table slot")).toBeInTheDocument()
  })

  it("shows NoPrices instead of the chart for an unpriced month", () => {
    renderApp(<UsageView {...base} priced={false} daily={[]} />)
    expect(screen.getByText(/No prices are set on this instance/)).toBeInTheDocument()
    expect(screen.queryByTestId("usage-chart")).not.toBeInTheDocument()
  })
})
