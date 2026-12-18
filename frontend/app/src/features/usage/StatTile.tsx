import type { ReactNode } from "react"
import { Card } from "@/components/ui/card"

/** A label over a single figure, for the usage totals. */
export function StatTile({ label, value }: { label: string; value: ReactNode }) {
  return (
    <Card variant="stat" className="gap-0.5 px-3.5 py-3">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-title tabular-nums">{value}</span>
    </Card>
  )
}
