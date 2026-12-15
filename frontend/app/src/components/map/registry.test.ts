/** The live-map registry: add, list, and unregister through the returned function. */
import type { Map as MaplibreMap } from "maplibre-gl"
import { describe, expect, it } from "vitest"
import { liveMaps, registerMap } from "./registry"

const fakeMap = () => ({}) as MaplibreMap

describe("map registry", () => {
  it("lists registered maps", () => {
    const a = fakeMap()
    const b = fakeMap()
    const offA = registerMap(a)
    const offB = registerMap(b)
    expect(liveMaps()).toEqual([a, b])
    offA()
    offB()
  })

  it("drops a map on unregister", () => {
    const a = fakeMap()
    const off = registerMap(a)
    off()
    expect(liveMaps()).not.toContain(a)
  })
})
