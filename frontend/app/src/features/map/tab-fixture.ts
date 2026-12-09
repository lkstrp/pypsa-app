/** Test helper: a map tab in the store, so a component reads its fields and scratch as in the app. */
import { createElement, type ReactNode } from "react"
import { FocusedTabProvider, useTabStore, type TabEntry } from "@/workspace"

/** Puts map `m1` of project `p1` in the store as the focused tab, with the given URL fields. */
export function seedMapTab(fields: Record<string, string> = {}) {
  const entry: TabEntry = {
    key: "m1",
    desc: { kind: "map", projectId: "p1", mapId: "m1" },
    state: { fields, scratch: {} },
  }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: { groups: [{ id: "g1", entries: [entry], activeKey: "m1" }], focusedGroupId: "g1" },
    },
  })
}

/** The focused map tab as the tab context, as the sidebar hosts a kind's view. */
export function InMapTab({ children }: { children: ReactNode }) {
  return createElement(FocusedTabProvider, null, children)
}

/** The active layer of the map's one selection, null when none is stored. */
export function activeLayer(): string | null {
  const entry = useTabStore.getState().projects.p1?.groups[0]?.entries.find((e) => e.key === "m1")
  const active = (entry?.state.scratch.layers as { active?: string } | undefined)?.active
  return active || null
}
