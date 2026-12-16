/** Test helper: a map tab in the store, so a component reads its fields and scratch as in the app. */
import { createElement, type ReactNode } from "react"
import { FocusedTabProvider, type TabDescriptor } from "@/workspace"
import { seedTabs, tabStateOf } from "@/workspace/layout/test-support"

const DESC: TabDescriptor = { kind: "map", projectId: "p1", mapId: "m1" }

/** Puts map `m1` of project `p1` on the stage as the focused tab, with the given view fields. */
export function seedMapTab(fields: Record<string, string> = {}) {
  seedTabs([DESC], { fields })
}

/** The focused map tab as the tab context, as the sidebar hosts a kind's view. */
export function InMapTab({ children }: { children: ReactNode }) {
  return createElement(FocusedTabProvider, null, children)
}

/** The active layer of the map's one selection, null when none is stored. */
export function activeLayer(): string | null {
  const active = (tabStateOf(DESC).scratch.layers as { active?: string } | undefined)?.active
  return active || null
}
