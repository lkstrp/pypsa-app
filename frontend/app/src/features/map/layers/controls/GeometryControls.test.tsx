import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { GeometryPayload } from "@/features/charts/geo-style"
import { geometryParams } from "../geometry"
import { GeometryControls } from "./GeometryControls"

const data = {
  data: {
    kind: "geometry",
    features: [
      {
        type: "Feature",
        geometry: null,
        properties: { name: "A", mw: 1, share: 0.2 },
      },
      {
        type: "Feature",
        geometry: null,
        properties: { name: "B", mw: 2, share: null },
      },
    ],
  },
} as unknown as GeometryPayload

const setup = (params = geometryParams.parse({})) => {
  const onParams = vi.fn()
  render(<GeometryControls params={params} data={data} onParams={onParams} />)
  return onParams
}

describe("GeometryControls", () => {
  it("switches the form through the schema", async () => {
    const onParams = setup()
    await userEvent.click(screen.getByRole("combobox", { name: "Form" }))
    await userEvent.click(await screen.findByRole("option", { name: "Points" }))
    expect(onParams).toHaveBeenLastCalledWith(geometryParams.parse({ form: "points" }))
  })

  it("names the form an automatic layer resolved to, keeping automatic as the value", () => {
    const drawn = { data: { ...data.data, form: "points" } } as unknown as GeometryPayload
    render(<GeometryControls params={geometryParams.parse({})} data={drawn} onParams={vi.fn()} />)
    expect(screen.getByRole("combobox", { name: "Form" })).toHaveTextContent("Automatic (Points)")
  })

  it("shows a bare Automatic before the layer has rendered", () => {
    render(<GeometryControls params={geometryParams.parse({})} data={null} onParams={vi.fn()} />)
    expect(screen.getByRole("combobox", { name: "Form" })).toHaveTextContent("Automatic")
  })

  it("offers the file's numeric properties the drawn features do not carry", async () => {
    // A fresh layer draws no value, so its features keep only `name`.
    const fresh = {
      data: {
        kind: "geometry",
        features: [{ type: "Feature", geometry: null, properties: { name: "A" } }],
        numeric: ["mw"],
      },
    } as unknown as GeometryPayload
    render(<GeometryControls params={geometryParams.parse({})} data={fresh} onParams={vi.fn()} />)
    await userEvent.click(screen.getByRole("combobox", { name: "Value" }))
    expect(await screen.findByRole("option", { name: "mw" })).toBeInTheDocument()
  })

  it("offers the payload's numeric properties as the value", async () => {
    const onParams = setup()
    await userEvent.click(screen.getByRole("combobox", { name: "Value" }))
    expect(await screen.findAllByRole("option")).toHaveLength(3) // None, mw, share
    expect(screen.queryByRole("option", { name: "name" })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("option", { name: "mw" }))
    expect(onParams).toHaveBeenLastCalledWith(geometryParams.parse({ query: { value: "mw" } }))
  })

  it("clears the value", async () => {
    const onParams = setup(geometryParams.parse({ query: { value: "mw" } }))
    await userEvent.click(screen.getByRole("combobox", { name: "Value" }))
    await userEvent.click(await screen.findByRole("option", { name: "None" }))
    expect(onParams).toHaveBeenLastCalledWith(geometryParams.parse({ query: { value: null } }))
  })
})
