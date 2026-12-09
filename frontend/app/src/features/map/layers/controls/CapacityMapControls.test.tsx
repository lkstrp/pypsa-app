import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { GeoPayload } from "@/features/charts/geo-style"
import { capacityMapParams } from "../capacity-map"
import { CapacityMapControls } from "./CapacityMapControls"

const data = {
  carriers: {
    gas: { color: "red", nice_name: "Gas" },
    wind: { color: "blue", nice_name: null },
  },
  data: { kind: "geo", pies: [] },
} as unknown as GeoPayload

const setup = (params = capacityMapParams.parse({})) => {
  const onParams = vi.fn()
  render(<CapacityMapControls params={params} data={data} onParams={onParams} />)
  return onParams
}

describe("CapacityMapControls", () => {
  it("switches the metric", async () => {
    const onParams = setup()
    await userEvent.click(screen.getByRole("combobox", { name: "Metric" }))
    await userEvent.click(await screen.findByRole("option", { name: "Installed capacity" }))
    expect(onParams).toHaveBeenLastCalledWith(
      capacityMapParams.parse({ query: { metric: "installed_capacity" } }),
    )
  })

  it("lists the payload's carriers and writes the ticked ones", async () => {
    const onParams = setup()
    await userEvent.click(screen.getByRole("checkbox", { name: "Gas" }))
    expect(screen.getByRole("checkbox", { name: "wind" })).toBeInTheDocument()
    expect(onParams).toHaveBeenLastCalledWith(
      capacityMapParams.parse({ query: { carrier: ["gas"] } }),
    )
  })

  it("unticking the last carrier keeps all", async () => {
    const onParams = setup(capacityMapParams.parse({ query: { carrier: ["gas"] } }))
    await userEvent.click(screen.getByRole("checkbox", { name: "Gas" }))
    expect(onParams).toHaveBeenLastCalledWith(capacityMapParams.parse({ query: { carrier: null } }))
  })

  it("writes the bus carrier", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Bus carrier"), "AC")
    expect(onParams).toHaveBeenLastCalledWith(
      capacityMapParams.parse({ query: { bus_carrier: "AC" } }),
    )
  })
})
