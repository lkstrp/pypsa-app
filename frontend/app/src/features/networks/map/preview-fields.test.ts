/** The URL fields and the network layer's params, the adapter that keeps existing links working. */
import { describe, expect, it } from "vitest"
import { networkParams } from "@/features/map"
import { MAP_FIELDS } from "./fields"
import { fieldsFromParams, paramsFromFields, type PreviewFields } from "./preview-fields"

const DEFAULTS = Object.fromEntries(
  MAP_FIELDS.map((f) => [f.name, f.default]),
) as unknown as PreviewFields

describe("paramsFromFields", () => {
  it("reads an old link's text fields as params", () => {
    const params = paramsFromFields({
      ...DEFAULTS,
      carrier: "gas",
      size: "s:optimal_capacity",
      buscolor: "none",
      width: "s:transmission",
      branchcolor: "a:Line.s_nom",
      buscmap: "plasma",
      branchcmap: "turbo",
      flow: false,
      pie: false,
      split: true,
      scale: "1.5",
      hidden: ["Line:AC"],
      hiddencarriers: ["gas"],
      geometry: true,
    })
    expect(params).toEqual({
      carrier: "gas",
      size: "s:optimal_capacity",
      busColor: "none",
      width: "s:transmission",
      branchColor: "a:Line.s_nom",
      busCmap: "plasma",
      branchCmap: "turbo",
      flow: false,
      pie: false,
      split: true,
      scale: 1.5,
      hiddenLayers: ["Line:AC"],
      hiddenCarriers: ["gas"],
      geometry: true,
    })
  })

  it("reads the unset fields as the layer's defaults", () => {
    expect(paramsFromFields(DEFAULTS)).toEqual(networkParams.parse({}))
  })

  it("falls back to scale 1 for text that is not a positive number", () => {
    for (const scale of ["", "abc", "0", "-2"])
      expect(paramsFromFields({ ...DEFAULTS, scale }).scale).toBe(1)
  })
})

describe("fieldsFromParams", () => {
  it("writes the scale as text and the layers under their field names", () => {
    const fields = fieldsFromParams(
      networkParams.parse({ scale: 0.5, hiddenLayers: ["Line:AC"], busColor: "s:x" }),
    )
    expect(fields).toMatchObject({ scale: "0.5", hidden: ["Line:AC"], buscolor: "s:x" })
  })

  it("round-trips params through the fields", () => {
    const params = networkParams.parse({
      carrier: "AC",
      size: "s:a",
      busColor: "s:b",
      width: "s:c",
      branchColor: "none",
      busCmap: "plasma",
      branchCmap: "turbo",
      flow: false,
      pie: false,
      split: true,
      scale: 2.25,
      hiddenLayers: ["Line:AC", "Link:"],
      hiddenCarriers: ["gas"],
      geometry: true,
    })
    expect(paramsFromFields({ ...DEFAULTS, ...fieldsFromParams(params) })).toEqual(params)
  })
})
