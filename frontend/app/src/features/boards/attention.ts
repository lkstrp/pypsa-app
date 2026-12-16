import type { ChartRefPart } from "@/lib/api/types"
import { markUnseen, openTab, tabKey } from "@/workspace"
import { scopeTab } from "./scope"

/**
 * Open the scope's tab in the background and flag its board section directly, since a
 * watcher would only baseline a tab opened just now.
 */
export function revealChartRef(part: ChartRefPart): void {
  const tab = scopeTab(part.scope_kind, part.project_id, part.scope_id)
  const { desc, section } = tab
  openTab(desc, { background: true, fields: { section } })
  markUnseen(tabKey(desc), section)
}
