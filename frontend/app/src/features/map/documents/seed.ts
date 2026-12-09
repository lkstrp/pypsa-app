import type { ClockValue } from "../clock/clock"
import type { LayerInstance } from "../layers/contract"
import type { NetworkParams } from "../layers/network/params"

/** What a new map document starts from. */
export interface MapDocumentSeed {
  version: 1
  name: string
  layers: LayerInstance<NetworkParams>[]
  clock: ClockValue
}

/** A map document of one network layer, carrying the network tab's params and committed clock. */
export function seedNetworkMap(input: {
  path: string
  name: string
  params: NetworkParams
  clock: ClockValue
}): MapDocumentSeed {
  return {
    version: 1,
    name: input.name,
    layers: [
      {
        id: "network",
        type: "network",
        source: { kind: "network", path: input.path },
        params: input.params,
        visible: true,
      },
    ],
    clock: input.clock,
  }
}
