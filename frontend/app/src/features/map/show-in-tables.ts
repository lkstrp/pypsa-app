/** The map tab's inspector opens a table row of the network that owns the layer. */
import { openTab, type TabDescriptor } from "@/workspace"

export function showInTables(projectId: string, path: string, component: string, row: string) {
  const desc: TabDescriptor = { kind: "network", path, projectId }
  openTab(desc, { fields: { section: "tables", component, row } })
}
