/** The maplibre instances alive on the page, so the feedback capture can read their canvases. */
import type { Map as MaplibreMap } from "maplibre-gl"

const maps = new Set<MaplibreMap>()

/** Adds `map` and returns the function that removes it. */
export function registerMap(map: MaplibreMap): () => void {
  maps.add(map)
  return () => {
    maps.delete(map)
  }
}

export function liveMaps(): MaplibreMap[] {
  return [...maps]
}
