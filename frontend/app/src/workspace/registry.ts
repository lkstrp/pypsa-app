import type { TabKind } from "./types"

/** A tab kind plus its URL token: the one open table from kind to behaviour. */
export type Renderer = TabKind & {
  /** Short name of the kind in layout links. Unique across renderers. */
  token: string
}

const byKind = new Map<string, Renderer>()

export function registerRenderer(renderer: Renderer): void {
  if (byKind.has(renderer.id))
    throw new Error(`Renderer for "${renderer.id}" is already registered`)
  for (const other of byKind.values()) {
    if (other.token === renderer.token) {
      throw new Error(
        `Token "${renderer.token}" of "${renderer.id}" is already used by "${other.id}"`,
      )
    }
  }
  byKind.set(renderer.id, renderer)
}

/** The renderer of a kind, or undefined for a kind nobody registered. */
export function rendererOf(kind: string): Renderer | undefined {
  return byKind.get(kind)
}

/** Every registered renderer, in registration order. */
export function renderers(): readonly Renderer[] {
  return [...byKind.values()]
}
