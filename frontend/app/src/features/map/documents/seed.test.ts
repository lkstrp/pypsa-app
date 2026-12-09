import { describe, expect, it } from "vitest"
import { LAYER_TYPES } from "../layers/registry"
import { networkParams } from "../layers/network/params"
import { seedNetworkMap } from "./seed"

describe("seedNetworkMap", () => {
  const params = networkParams.parse({ carrier: "AC", geometry: true })
  const clock = { step: "D", at: 3 } as const

  it("seeds one network layer carrying the tab's params and committed clock", () => {
    const seed = seedNetworkMap({ path: "results/base.record", name: "base", params, clock })
    expect(seed).toEqual({
      version: 1,
      name: "base",
      layers: [
        {
          id: "network",
          type: "network",
          source: { kind: "network", path: "results/base.record" },
          params,
          visible: true,
        },
      ],
      clock: { step: "D", at: 3 },
    })
  })

  it("passes the registry's layer parse", () => {
    const [layer] = seedNetworkMap({ path: "n1", name: "n", params, clock }).layers
    expect(LAYER_TYPES.parse(layer)).toMatchObject({ type: "network", params })
  })
})
