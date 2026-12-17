/** Test helper: the map tab that `seedMapTab` seeds, as the tab context. */
import type { ReactNode } from "react"
import { focusedPane, TabProvider, useLayoutStore } from "@/workspace"
import { MAP_TAB } from "./tab-fixture"

/** Hosts its children in the seeded map tab's context, as the tab's pane does. */
export function InMapTab({ children }: { children: ReactNode }) {
  const paneId = focusedPane(useLayoutStore.getState())?.id ?? ""
  return (
    <TabProvider paneId={paneId} desc={MAP_TAB}>
      {children}
    </TabProvider>
  )
}
