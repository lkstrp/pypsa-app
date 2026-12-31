import { fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { GeoPayload } from "@/lib/chart-style"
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

  it("still offers the other carriers once one alone is selected", () => {
    // The render filters by `carrier`, so its styles and pies hold gas only; `choices` does not.
    const filtered = {
      carriers: { gas: { color: "red", nice_name: "Gas" } },
      data: { kind: "geo", pies: [], choices: ["gas", "wind"] },
    } as unknown as GeoPayload
    render(
      <CapacityMapControls
        params={capacityMapParams.parse({ query: { carrier: ["gas"] } })}
        data={filtered}
        onParams={vi.fn()}
      />,
    )
    expect(screen.getByRole("checkbox", { name: "Gas" })).toBeChecked()
    expect(screen.getByRole("checkbox", { name: "wind" })).not.toBeChecked()
  })

  // Counted, since the time is the checkbox library's and the runner's, not the lookup's.
  it("reads each of 200 chosen carriers a fixed number of times, all checked", () => {
    const carrier = Array.from({ length: 200 }, (_, i) => String(i).padStart(255, "c"))
    const params = capacityMapParams.parse({ query: { carrier } })
    let reads = 0
    const counted = new Proxy(params.query.carrier!, {
      get(target, key, receiver) {
        if (typeof key === "string" && /^\d+$/.test(key)) reads++
        return Reflect.get(target, key, receiver)
      },
    })
    render(
      <CapacityMapControls
        params={{ ...params, query: { ...params.query, carrier: counted } }}
        data={null}
        onParams={vi.fn()}
      />,
    )
    expect(reads).toBeGreaterThan(0)
    expect(reads).toBeLessThanOrEqual(5 * carrier.length)
    const boxes = screen.getAllByRole("checkbox")
    expect(boxes).toHaveLength(200)
    expect(boxes.every((b) => b.getAttribute("aria-checked") === "true")).toBe(true)
  })

  it("unticking the last carrier keeps all", async () => {
    const onParams = setup(capacityMapParams.parse({ query: { carrier: ["gas"] } }))
    await userEvent.click(screen.getByRole("checkbox", { name: "Gas" }))
    expect(onParams).toHaveBeenLastCalledWith(capacityMapParams.parse({ query: { carrier: null } }))
  })

  it("writes the bus carrier on Enter, not per keystroke", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Bus carrier"), "AC")
    expect(onParams).not.toHaveBeenCalled()
    await userEvent.keyboard("{Enter}")
    expect(onParams).toHaveBeenCalledOnce()
    expect(onParams).toHaveBeenLastCalledWith(
      capacityMapParams.parse({ query: { bus_carrier: "AC" } }),
    )
  })

  it("writes the bus carrier on blur and clears it when emptied", async () => {
    const onParams = setup(capacityMapParams.parse({ query: { bus_carrier: "AC" } }))
    await userEvent.clear(screen.getByLabelText("Bus carrier"))
    await userEvent.tab()
    expect(onParams).toHaveBeenLastCalledWith(
      capacityMapParams.parse({ query: { bus_carrier: null } }),
    )
  })

  it("does not rewrite an unchanged bus carrier on blur", async () => {
    const onParams = setup()
    await userEvent.click(screen.getByLabelText("Bus carrier"))
    await userEvent.tab()
    expect(onParams).not.toHaveBeenCalled()
  })

  it("resyncs the bus carrier when the params change from elsewhere", () => {
    const view = render(
      <CapacityMapControls
        params={capacityMapParams.parse({ query: { bus_carrier: "AC" } })}
        data={data}
        onParams={vi.fn()}
      />,
    )
    expect(screen.getByLabelText("Bus carrier")).toHaveValue("AC")
    view.rerender(
      <CapacityMapControls
        params={capacityMapParams.parse({ query: { bus_carrier: "DC" } })}
        data={data}
        onParams={vi.fn()}
      />,
    )
    expect(screen.getByLabelText("Bus carrier")).toHaveValue("DC")
  })

  it("keeps unfinished typing while the committed carrier is unchanged", async () => {
    const params = capacityMapParams.parse({ query: { bus_carrier: "AC" } })
    const view = render(<CapacityMapControls params={params} data={data} onParams={vi.fn()} />)
    await userEvent.type(screen.getByLabelText("Bus carrier"), "x")
    view.rerender(
      <CapacityMapControls
        params={capacityMapParams.parse({ query: { bus_carrier: "AC" } })}
        data={data}
        onParams={vi.fn()}
      />,
    )
    expect(screen.getByLabelText("Bus carrier")).toHaveValue("ACx")
  })

  it("does not commit on the Enter that confirms an IME composition", () => {
    const onParams = setup()
    const input = screen.getByLabelText("Bus carrier")
    fireEvent.change(input, { target: { value: "ＡＣ" } })
    fireEvent.keyDown(input, { key: "Enter", isComposing: true })
    expect(onParams).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: "Enter" })
    expect(onParams).toHaveBeenLastCalledWith(
      capacityMapParams.parse({ query: { bus_carrier: "ＡＣ" } }),
    )
  })

  it("disables every control when told to", () => {
    render(
      <CapacityMapControls
        params={capacityMapParams.parse({})}
        data={data}
        onParams={vi.fn()}
        disabled
      />,
    )
    expect(screen.getByRole("combobox", { name: "Metric" })).toBeDisabled()
    expect(screen.getByLabelText("Bus carrier")).toBeDisabled()
    expect(screen.getByRole("checkbox", { name: "Gas" })).toHaveAttribute("aria-disabled", "true")
  })
})
