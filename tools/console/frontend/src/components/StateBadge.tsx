/** A batch's lifecycle state as a badge, with a variant and a human label per state. */
import { Badge } from "@/components/ui/badge"
import type { BadgeVariant } from "@/components/ui/badge-variants"

const STATES: Record<string, { label: string; variant: BadgeVariant }> = {
  queued: { label: "Queued", variant: "muted" },
  running: { label: "Running", variant: "info" },
  finished: { label: "Finished", variant: "success" },
  failed: { label: "Failed", variant: "destructive" },
  cancelled: { label: "Cancelled", variant: "warning" },
  skipped: { label: "Skipped", variant: "muted" },
}

export function StateBadge({ state }: { state: string }) {
  const known = STATES[state]
  return <Badge variant={known?.variant ?? "muted"}>{known?.label ?? state}</Badge>
}
