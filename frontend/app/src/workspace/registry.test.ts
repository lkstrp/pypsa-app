import { describe, expect, it } from "vitest"
import "./kinds"
import { registerRenderer, rendererOf, renderers } from "./registry"
import type { Renderer } from "./registry"

describe("renderer registry", () => {
  it("holds the built-ins with their URL tokens", () => {
    const tokens = Object.fromEntries(renderers().map((r) => [r.id, r.token]))
    expect(tokens).toEqual({
      chart: "chart",
      compare: "cmp",
      file: "file",
      home: "home",
      inputs: "inputs",
      map: "map",
      network: "net",
      report: "report",
      run: "run",
      table: "table",
    })
  })

  it("returns undefined for an unknown kind", () => {
    expect(rendererOf("sheet")).toBeUndefined()
    expect(rendererOf("toString")).toBeUndefined()
    expect(rendererOf("__proto__")).toBeUndefined()
  })

  it("rejects a token already taken by another kind", () => {
    const clash = { id: "sheet", token: "map" } as unknown as Renderer
    expect(() => registerRenderer(clash)).toThrow(/Token "map"/)
    expect(rendererOf("sheet")).toBeUndefined()
  })

  it("rejects a kind registered twice", () => {
    const dup = { id: "map", token: "map2" } as unknown as Renderer
    expect(() => registerRenderer(dup)).toThrow(/already/)
  })

  it("accepts a new kind", () => {
    const sheet = { id: "sheet", token: "sheet" } as unknown as Renderer
    registerRenderer(sheet)
    expect(rendererOf("sheet")).toBe(sheet)
  })
})
