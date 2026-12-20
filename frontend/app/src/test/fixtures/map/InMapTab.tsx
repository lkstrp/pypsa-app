/** Test helper: the map tab that `seedMapTab` seeds, as the tab context. */
import type { ReactNode } from "react"
import { focusedGroup, TabProvider, useLayoutStore } from "@/workspace"
import { MAP_TAB } from "./tab-fixture"

/** Hosts its children in the seeded map tab's context, as the tab's group does. */
export function InMapTab({ children }: { children: ReactNode }) {
  const groupId = focusedGroup(useLayoutStore.getState())?.id ?? ""
  return (
    <TabProvider groupId={groupId} desc={MAP_TAB}>
      {children}
    </TabProvider>
  )
}
