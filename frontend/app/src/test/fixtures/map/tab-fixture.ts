/** Test helper: a map tab in the store, so a component reads its fields and scratch as in the app. */
import type { TabDescriptor } from "@/workspace"
import { seedTabs, tabStateOf } from "@/workspace/layout/test-support"

export { InMapTab } from "./InMapTab"

export const MAP_TAB: TabDescriptor = { kind: "map", projectId: "p1", mapId: "m1" }

/** Puts map `m1` of project `p1` on the stage as the focused tab, with the given view fields. */
export function seedMapTab(fields: Record<string, string> = {}) {
  seedTabs([MAP_TAB], { fields })
}

/** The active layer of the map's one selection, null when none is stored. */
export function activeLayer(): string | null {
  const active = (tabStateOf(MAP_TAB).scratch.layers as { active?: string } | undefined)?.active
  return active || null
}
