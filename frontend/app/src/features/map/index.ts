/**
 * The map feature: the project Map tab's explorer kind, the stage, the "Open on map" dialog and the
 * input-layer scene converter. This barrel exports the kind, `AddToMap`, `OpenOnMap` and `MapActions`,
 * and the engine pieces the network tab's preview composes. The stage, the dialog and the scene stay
 * out of it so maplibre stays out of the eager chunks.
 */
export { MAP_KIND, type MapDescriptor } from "./kind"
export { AddToMap } from "./AddToMap"
export { OpenOnMap } from "./OpenOnMap"
export { MapActions } from "./MapActions"

// The network tab's preview runs one network layer on the engine.
export { TimeStrip } from "./clock/TimeStrip"
export { clockOf, formatClock, parseClock, selectionOf, type ClockValue } from "./clock/clock"
export { useLayerMap } from "./use-layer-map"
export { LAYER_TYPES } from "./layers/registry"
export { NetworkToolbar } from "./layers/network/toolbar"
export { BUS_PREFIX } from "./layers/network/derive"
export { branchKeys, type BranchLayer } from "./layers/network/scene"
export { networkParams, type NetworkParams } from "./layers/network/params"
export type { MapMode } from "./selection/use-map-selection"
export { MapTools } from "./MapTools"
export { seedNetworkMap } from "./documents/seed"
export { useOpenAsMap } from "./documents/use-open-as-map"
export { SEARCH_MIN_ZOOM } from "./selection/selection"
