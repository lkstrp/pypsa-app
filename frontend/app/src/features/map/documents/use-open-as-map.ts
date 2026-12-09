import type { MapDocumentSeed } from "./seed"

/**
 * Creates a map document from a seed, opens its map tab and lists it under Maps. Null while no
 * create-map-document query exists in `lib/api/queries`, which keeps "Open as map" hidden.
 */
export function useOpenAsMap(): ((seed: MapDocumentSeed) => void) | null {
  return null
}
