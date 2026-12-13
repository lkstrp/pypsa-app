import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { GridPayload } from "@/features/charts/geo-style"
import { gridParams } from "../grid"
import { GridControls } from "./GridControls"

const data = {
  data: {
    kind: "grid",
    values: [[2, 8]],
    x: [0, 1],
    y: [0],
    bbox: [0, 0, 1, 1],
    factor: 1,
  },
} as unknown as GridPayload

const setup = (params = gridParams.parse({})) => {
  const onParams = vi.fn()
  render(<GridControls params={params} data={data} onParams={onParams} />)
  return onParams
}

describe("GridControls", () => {
  it("writes a band through the schema", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Band"), "3")
    expect(onParams).toHaveBeenLastCalledWith(gridParams.parse({ query: { band: 3 } }))
  })

  it("does not write band 0", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Band"), "0")
    expect(onParams).not.toHaveBeenCalled()
  })

  it("offers no range for a classed grid", () => {
    setup(
      gridParams.parse({
        query: { classes: [{ codes: [1], label: "Forest" }] },
      }),
    )
    expect(screen.queryByLabelText("Range min")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Range max")).not.toBeInTheDocument()
    expect(screen.getByLabelText("Colormap")).toBeInTheDocument()
  })

  it("labels the range inputs Min and Max", () => {
    setup()
    expect(screen.getByText("Min")).toBeInTheDocument()
    expect(screen.getByText("Max")).toBeInTheDocument()
  })

  it("writes a complete range and shows the data's extent as the placeholder", async () => {
    const onParams = setup()
    expect(screen.getByLabelText("Range min")).toHaveAttribute("placeholder", "2")
    expect(screen.getByLabelText("Range max")).toHaveAttribute("placeholder", "8")
    await userEvent.type(screen.getByLabelText("Range min"), "1")
    await userEvent.type(screen.getByLabelText("Range max"), "5")
    expect(onParams).toHaveBeenLastCalledWith(gridParams.parse({ query: { range: [1, 5] } }))
  })

  it("rounds the extent placeholder of a float32 grid, without grouping", () => {
    const floats = {
      data: { ...data.data, values: [[Math.fround(0.1), Math.fround(123456.7)]] },
    } as GridPayload
    render(<GridControls params={gridParams.parse({})} data={floats} onParams={vi.fn()} />)
    expect(screen.getByLabelText("Range min")).toHaveAttribute("placeholder", "0.1")
    expect(screen.getByLabelText("Range max")).toHaveAttribute("placeholder", "123500")
  })

  it("refuses a half-filled range", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Range min"), "1")
    expect(onParams).not.toHaveBeenCalled()
  })

  it("refuses an inverted range", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Range min"), "10")
    await userEvent.type(screen.getByLabelText("Range max"), "5")
    expect(onParams).not.toHaveBeenCalled()
  })

  it("shows the range of params that change from elsewhere", () => {
    const onParams = vi.fn()
    const view = render(
      <GridControls
        params={gridParams.parse({ query: { range: [1, 5] } })}
        data={data}
        onParams={onParams}
      />,
    )
    expect(screen.getByLabelText("Range max")).toHaveValue(5)
    view.rerender(
      <GridControls
        params={gridParams.parse({ query: { range: [2, 9] } })}
        data={data}
        onParams={onParams}
      />,
    )
    expect(screen.getByLabelText("Range min")).toHaveValue(2)
    expect(screen.getByLabelText("Range max")).toHaveValue(9)
  })

  it("clears the range when both ends are emptied", async () => {
    const onParams = setup(gridParams.parse({ query: { range: [1, 5] } }))
    await userEvent.clear(screen.getByLabelText("Range min"))
    expect(onParams).not.toHaveBeenCalled()
    await userEvent.clear(screen.getByLabelText("Range max"))
    expect(onParams).toHaveBeenLastCalledWith(gridParams.parse({ query: { range: null } }))
  })

  it("picks a colormap into the style", async () => {
    const onParams = setup()
    await userEvent.click(screen.getByRole("combobox", { name: "Colormap" }))
    await userEvent.click(await screen.findByRole("option", { name: "Plasma" }))
    expect(onParams).toHaveBeenLastCalledWith(gridParams.parse({ style: { colormap: "plasma" } }))
  })

  it("flags an inverted range on both inputs and writes nothing", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Range min"), "10")
    await userEvent.type(screen.getByLabelText("Range max"), "5")
    expect(onParams).not.toHaveBeenCalled()
    expect(screen.getByLabelText("Range min")).toHaveAttribute("aria-invalid", "true")
    expect(screen.getByLabelText("Range max")).toHaveAttribute("aria-invalid", "true")
    expect(screen.getByRole("alert")).toHaveTextContent("Min is above Max")
    expect(screen.getByLabelText("Range min")).toHaveValue(10)
    expect(screen.getByLabelText("Range max")).toHaveValue(5)
  })

  it("clears the range error on the next valid range", async () => {
    const onParams = setup()
    await userEvent.type(screen.getByLabelText("Range min"), "10")
    await userEvent.type(screen.getByLabelText("Range max"), "5")
    await userEvent.clear(screen.getByLabelText("Range min"))
    await userEvent.type(screen.getByLabelText("Range min"), "1")
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.getByLabelText("Range min")).not.toHaveAttribute("aria-invalid", "true")
    expect(onParams).toHaveBeenLastCalledWith(gridParams.parse({ query: { range: [1, 5] } }))
  })

  it("labels the range as a group of its two inputs", () => {
    setup()
    const group = screen.getByRole("group", { name: "Range" })
    expect(group).toContainElement(screen.getByLabelText("Range min"))
    expect(group).toContainElement(screen.getByLabelText("Range max"))
  })

  it("focuses the control when its label is clicked", async () => {
    setup()
    await userEvent.click(screen.getByText("Band"))
    expect(screen.getByLabelText("Band")).toHaveFocus()
  })

  it("disables every control when told to", () => {
    render(<GridControls params={gridParams.parse({})} data={data} onParams={vi.fn()} disabled />)
    expect(screen.getByLabelText("Band")).toBeDisabled()
    expect(screen.getByRole("combobox", { name: "Colormap" })).toBeDisabled()
    expect(screen.getByLabelText("Range min")).toBeDisabled()
    expect(screen.getByLabelText("Range max")).toBeDisabled()
  })
})
