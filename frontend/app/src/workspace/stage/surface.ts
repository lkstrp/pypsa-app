import { rendererOf, type Renderer } from "../registry"
import type { TabDescriptor } from "../kinds"
import type { SurfaceRef } from "../layout/model"

export interface ResolvedSurface {
  ref: SurfaceRef
  renderer: Renderer | undefined
  /** Null when the kind is unknown or the id does not decode: a placeholder tab. */
  desc: TabDescriptor | null
  /** `token.id`, what a placeholder shows. */
  token: string
}

export function resolveSurface(ref: SurfaceRef, projectId: string): ResolvedSurface {
  const renderer = rendererOf(ref.kind)
  const desc = (renderer?.decodeId(ref.id, projectId) as TabDescriptor | null | undefined) ?? null
  return { ref, renderer, desc, token: `${renderer?.token ?? ref.kind}.${ref.id}` }
}

/** The kind's label as a lower-case singular noun. */
export function nounOf(renderer: Renderer | undefined): string {
  const label = renderer?.explorer?.label
  return renderer?.noun ?? (label ? label.replace(/s$/, "").toLowerCase() : "item")
}

/** What a tab shows while its name is unknown (the item is loading, gone or failed): the kind's noun. */
export function nameFallback(renderer: Renderer | undefined): string {
  const noun = nounOf(renderer)
  return noun.charAt(0).toUpperCase() + noun.slice(1)
}
