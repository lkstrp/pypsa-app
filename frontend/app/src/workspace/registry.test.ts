import { describe, expect, it } from "vitest"
import "./kinds"
import { registerRenderer, rendererOf, renderers } from "./registry"
import type { Renderer } from "./registry"

describe("renderer registry", () => {
  it("holds the nine built-ins with their URL tokens", () => {
    const tokens = Object.fromEntries(renderers().map((r) => [r.id, r.token]))
    expect(tokens).toEqual({
      activity: "act",
      compare: "cmp",
      home: "home",
      inputs: "inputs",
      library: "lib",
      map: "map",
      network: "net",
      report: "report",
      run: "run",
    })
  })

  it("returns undefined for an unknown kind", () => {
    expect(rendererOf("chart")).toBeUndefined()
    expect(rendererOf("toString")).toBeUndefined()
    expect(rendererOf("__proto__")).toBeUndefined()
  })

  it("returns null from decodeId for an id it cannot decode", () => {
    expect(rendererOf("map")!.decodeId("", "p1")).toBeNull()
    expect(rendererOf("run")!.decodeId("a/b", "p1")).toBeNull()
  })

  it("gives every renderer a distinct token", () => {
    const tokens = renderers().map((r) => r.token)
    expect(new Set(tokens).size).toBe(tokens.length)
  })

  it("rejects a token already taken by another kind", () => {
    const clash = { id: "chart", token: "map" } as unknown as Renderer
    expect(() => registerRenderer(clash)).toThrow(/Token "map"/)
    expect(rendererOf("chart")).toBeUndefined()
  })

  it("rejects a kind registered twice", () => {
    const dup = { id: "map", token: "map2" } as unknown as Renderer
    expect(() => registerRenderer(dup)).toThrow(/already/)
  })

  it("accepts a new kind", () => {
    const chart = { id: "chart", token: "chart" } as unknown as Renderer
    registerRenderer(chart)
    expect(rendererOf("chart")).toBe(chart)
  })
})
