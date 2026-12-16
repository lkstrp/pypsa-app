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
