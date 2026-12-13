/** Pure edits of a map spec. `layers` is bottom-first, the panel shows it top-first. */
import type { MapLayerSpec, MapSource, MapSpec } from "@/lib/api/types"

const layersOf = (spec: MapSpec): MapLayerSpec[] => spec.layers ?? []

export const newLayerId = (): string => crypto.randomUUID()

/** The layer's name, else the basename of its source path. */
export function layerName(layer: Pick<MapLayerSpec, "name" | "source">): string {
  return layer.name || layer.source.path.split("/").pop() || layer.source.path
}

export const addLayer = (spec: MapSpec, layer: MapLayerSpec): MapSpec => ({
  ...spec,
  layers: [...layersOf(spec), layer],
})

/** Reorder to the given ids, top first; layers not listed keep their place at the bottom. */
export function moveLayers(spec: MapSpec, topFirstIds: string[]): MapSpec {
  const layers = layersOf(spec)
  const byId = new Map(layers.map((l) => [l.id, l]))
  const listed = topFirstIds.flatMap((id) => byId.get(id) ?? []).reverse()
  const rest = layers.filter((l) => !topFirstIds.includes(l.id))
  return { ...spec, layers: [...rest, ...listed] }
}

export const patchLayer = (spec: MapSpec, id: string, patch: Partial<MapLayerSpec>): MapSpec => ({
  ...spec,
  layers: layersOf(spec).map((l) => (l.id === id ? { ...l, ...patch } : l)),
})

export const removeLayer = (spec: MapSpec, id: string): MapSpec => ({
  ...spec,
  layers: layersOf(spec).filter((l) => l.id !== id),
})

/** A copy just above the original, with a new id. */
export function duplicateLayer(spec: MapSpec, id: string): MapSpec {
  const layers = layersOf(spec)
  const at = layers.findIndex((l) => l.id === id)
  if (at < 0) return spec
  const source = layers[at]!
  const copy: MapLayerSpec = {
    ...structuredClone(source),
    id: newLayerId(),
    name: `${layerName(source)} copy`,
  }
  return { ...spec, layers: [...layers.slice(0, at + 1), copy, ...layers.slice(at + 1)] }
}

/** Record the source hash the user has now seen. */
export function markSeen(spec: MapSpec, id: string, hash: string): MapSpec {
  const layer = layersOf(spec).find((l) => l.id === id)
  return layer ? patchLayer(spec, id, { source: { ...layer.source, hash } }) : spec
}

/** Key of a ready hash, so a repaired layer never takes the old hash. */
export const hashKey = (id: string, source: { kind: string; path: string }) =>
  `${id}\n${source.kind}\n${source.path}`

/**
 * Save the first ready hash of each layer that has none, the baseline the "changed"
 * status compares against. Returns the same spec when nothing needed one.
 */
export function seedHashes(spec: MapSpec, readyHashes: Record<string, string>): MapSpec {
  const layers = layersOf(spec)
  const hashOf = (l: MapLayerSpec) => readyHashes[hashKey(l.id, l.source)]
  const unseeded = layers.filter((l) => !l.source.hash && hashOf(l))
  if (unseeded.length === 0) return spec
  return {
    ...spec,
    layers: layers.map((l) =>
      !l.source.hash && hashOf(l) ? { ...l, source: { ...l.source, hash: hashOf(l) } } : l,
    ),
  }
}

/** Point the layer at another source, keeping its params. */
export const repairSource = (spec: MapSpec, id: string, source: MapSource): MapSpec =>
  patchLayer(spec, id, { source })
