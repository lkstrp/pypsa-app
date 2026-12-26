import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { GeometryPayload } from "@/lib/chart-style"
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
    await userEvent.click(screen.getByRole("button", { name: "Points" }))
    expect(onParams).toHaveBeenLastCalledWith(geometryParams.parse({ form: "points" }))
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

  it("clears the area measure when a property is picked", async () => {
    const onParams = setup(geometryParams.parse({ query: { measure: "area" } }))
    const value = screen.getByRole("combobox", { name: "Value" })
    expect(value).toHaveTextContent("Computed area")
    await userEvent.click(value)
    await userEvent.click(await screen.findByRole("option", { name: "mw" }))
    expect(onParams).toHaveBeenLastCalledWith(geometryParams.parse({ query: { value: "mw" } }))
  })

  it("keeps the area measure when its entry is picked again", async () => {
    const onParams = setup(geometryParams.parse({ query: { measure: "area" } }))
    await userEvent.click(screen.getByRole("combobox", { name: "Value" }))
    await userEvent.click(await screen.findByRole("option", { name: "Computed area" }))
    expect(onParams).not.toHaveBeenCalled()
  })

  describe("on polygons with an area property", () => {
    // The drawn `area` is the computed one while the measure is active.
    const polygons = (numeric: string[]) =>
      ({
        data: {
          kind: "geometry",
          geometry: "polygon",
          features: [{ type: "Feature", geometry: null, properties: { area: 12.5 } }],
          numeric,
        },
      }) as unknown as GeometryPayload
    const open = async (query: object, numeric = ["area"]) => {
      const onParams = vi.fn()
      const params = geometryParams.parse({ query })
      render(<GeometryControls params={params} data={polygons(numeric)} onParams={onParams} />)
      await userEvent.click(screen.getByRole("combobox", { name: "Value" }))
      await screen.findAllByRole("option")
      return onParams
    }

    it("picks the property while the measure is active", async () => {
      const onParams = await open({ measure: "area" })
      await userEvent.click(screen.getByRole("option", { name: "area" }))
      expect(onParams).toHaveBeenLastCalledWith(geometryParams.parse({ query: { value: "area" } }))
    })

    it("goes back to the measure from the property", async () => {
      const onParams = await open({ value: "area" })
      await userEvent.click(screen.getByRole("option", { name: "Computed area" }))
      expect(onParams).toHaveBeenLastCalledWith(
        geometryParams.parse({ query: { measure: "area", value: null } }),
      )
    })

    it("does not offer the computed area as a property", async () => {
      await open({ measure: "area" }, [])
      expect(screen.queryByRole("option", { name: "area" })).not.toBeInTheDocument()
    })
  })

  it("shows the form as a segmented group", () => {
    setup(geometryParams.parse({ form: "lines" }))
    expect(screen.getByRole("button", { name: "Lines" })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: "Points" })).toHaveAttribute("aria-pressed", "false")
  })

  it("keeps a property named none apart from the None option", async () => {
    const odd = {
      data: {
        kind: "geometry",
        features: [{ type: "Feature", geometry: null, properties: { none: 1, mw: 2 } }],
      },
    } as unknown as GeometryPayload
    const onParams = vi.fn()
    render(<GeometryControls params={geometryParams.parse({})} data={odd} onParams={onParams} />)
    await userEvent.click(screen.getByRole("combobox", { name: "Value" }))
    await userEvent.click(await screen.findByRole("option", { name: "none" }))
    expect(onParams).toHaveBeenLastCalledWith(geometryParams.parse({ query: { value: "none" } }))
  })

  it("shows the joined column as the value and disables the select", () => {
    const joined = geometryParams.parse({
      query: {
        value: "mw",
        join: {
          aggregate: "sum",
          file: "data/x.csv",
          on: "id",
          value: "demand",
        },
      },
    })
    setup(joined)
    const value = screen.getByRole("combobox", { name: "Value" })
    expect(value).toBeDisabled()
    expect(value).toHaveTextContent("demand")
  })

  it("disables every control when told to", () => {
    render(
      <GeometryControls
        params={geometryParams.parse({})}
        data={data}
        onParams={vi.fn()}
        disabled
      />,
    )
    expect(screen.getByRole("combobox", { name: "Value" })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Points" })).toBeDisabled()
  })

  it("opens the value select when its label is clicked", async () => {
    setup()
    await userEvent.click(screen.getByText("Value"))
    expect(screen.getByRole("combobox", { name: "Value" })).toHaveAttribute("aria-expanded", "true")
  })
})
