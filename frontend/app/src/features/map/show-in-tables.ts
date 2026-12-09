/** The map tab's inspector opens a table row of the network that owns the layer. */
import { openTab, setFocusedFields } from "@/workspace"

export function showInTables(projectId: string, path: string, component: string, row: string) {
  openTab({ kind: "network", path, projectId })
  // `openTab` focuses the tab, so the focused-tab patch lands on it.
  setFocusedFields({ section: "tables", component, row })
}
