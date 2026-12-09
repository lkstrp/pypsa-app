/**
 * The map feature: the project Map tab's explorer kind, the stage and the input-layer scene
 * converter. This barrel exports only the kind; the stage and the scene stay out of it so maplibre
 * stays out of the eager chunks.
 */
export { MAP_KIND, type MapDescriptor } from "./kind"
