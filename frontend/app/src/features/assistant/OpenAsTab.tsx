import { PanelRight } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { descriptorOf, openItemTab } from "@/workspace"

/** Opens the item tab of a chart or table address, which shows its current version. */
export function OpenAsTab({ projectId, address }: { projectId: string; address: string }) {
  const [, kind, id] = /^(chart|table):([^@]+)/.exec(address) ?? []
  const desc = id ? descriptorOf(kind as "chart" | "table", id, projectId) : null
  if (!desc) return null
  return (
    <IconButton label="Open as tab" type="button" onClick={() => openItemTab(desc)}>
      <PanelRight className="size-3.5" />
    </IconButton>
  )
}
