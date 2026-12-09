/** The one file that lists the layer types. */
import { capacityMapType } from "./capacity-map"
import type { LayerRegistry } from "./contract"
import { geometryType } from "./geometry"
import { gridType } from "./grid"
import { networkType } from "./network/type"
import { createRegistry } from "./registry-core"

export { capacityMapType, geometryType, gridType, networkType }
export { definitionOf, instanceOfDefinition } from "./chart-query"

export const LAYER_TYPES: LayerRegistry = createRegistry([
  gridType,
  geometryType,
  capacityMapType,
  networkType,
])
