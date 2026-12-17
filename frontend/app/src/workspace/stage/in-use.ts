import { IN_USE_MS } from "../layout/assistant"
import { findTabPane, refKey, type Layout, type SurfaceRef } from "../layout/model"
import { useLayoutStore } from "../layout/store"

/** When the user last touched a pane, by project and pane id. Not persisted. */
const lastTouch = new Map<string, number>()
const keyOf = (projectId: string, paneId: string) => `${projectId}|${paneId}`

export function markInteraction(projectId: string, paneId: string, now = Date.now()) {
  lastTouch.set(keyOf(projectId, paneId), now)
}

/** In use when its pane in `layout` was touched within `IN_USE_MS`, or when it holds unsaved changes. */
export function isInUse(
  projectId: string,
  ref: SurfaceRef,
  layout: Layout,
  now = Date.now(),
): boolean {
  if (useLayoutStore.getState().projects[projectId]?.dirty[refKey(ref)]) return true
  const pane = findTabPane(layout, ref)
  const at = pane && lastTouch.get(keyOf(projectId, pane.id))
  return at !== undefined && now - at < IN_USE_MS
}
