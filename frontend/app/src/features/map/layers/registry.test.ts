import { describe, expect, it } from "vitest"
import { LAYER_TYPES } from "./registry"

const file = (path: string) => ({ kind: "file" as const, path })

describe("layer registry types", () => {
  it("lists the accepting types for a source", () => {
    expect(LAYER_TYPES.typesFor(file("a/wind.tif"))).toEqual(["grid"])
    expect(LAYER_TYPES.typesFor(file("a/wind.NC"))).toEqual(["grid"])
    expect(LAYER_TYPES.typesFor(file("a/wind.nc4"))).toEqual(["grid"])
    expect(LAYER_TYPES.typesFor(file("a/wind.netcdf"))).toEqual(["grid"])
    expect(LAYER_TYPES.typesFor(file("regions.geojson"))).toEqual(["geometry"])
    expect(LAYER_TYPES.typesFor({ kind: "network", path: "n.nc" })).toEqual([
      "capacity_map",
      "network",
    ])
    expect(LAYER_TYPES.typesFor(file("table.csv"))).toEqual([])
  })

  it("infers the first accepting type, or null", () => {
    expect(LAYER_TYPES.inferType(file("a.tiff"))).toBe("grid")
    expect(LAYER_TYPES.inferType(file("a.geojson"))).toBe("geometry")
    expect(LAYER_TYPES.inferType(file("a.csv"))).toBeNull()
  })

  it("keeps every type's default params parseable", () => {
    for (const id of ["grid", "geometry", "capacity_map"]) {
      expect(() => LAYER_TYPES.defaults(id)).not.toThrow()
    }
  })
})
