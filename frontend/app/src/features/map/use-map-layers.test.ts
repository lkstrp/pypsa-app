import { describe, expect, it } from "vitest"
import { withDefaults } from "./use-map-layers"

const base = {
  id: "a",
  source: { kind: "network", path: "networks/n.record" },
  visible: true,
} as const

describe("withDefaults", () => {
  it("fills a stored network layer's missing params with the type's defaults", () => {
    const out = withDefaults({ ...base, type: "network", params: { carrier: "AC" } })
    expect(out.params).toMatchObject({ carrier: "AC", size: "", flow: true, hiddenLayers: [] })
  })

  it("keeps params the type's schema refuses, and an unknown type, as stored", () => {
    const bad = { ...base, type: "network", params: { nope: 1 } }
    expect(withDefaults(bad)).toBe(bad)
    const unknown = { ...base, type: "nope", params: {} }
    expect(withDefaults(unknown)).toBe(unknown)
  })
})
