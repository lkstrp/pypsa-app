/** A session's outcome as a badge, coloured by kind and labelled with the console's own wording. */
import { Badge } from "@/components/ui/badge"
import type { BadgeVariant } from "@/components/ui/badge-variants"
import type { Outcome } from "@/lib/api/client"

const VARIANTS: Record<Outcome["kind"], BadgeVariant> = {
  finished: "success",
  abandoned: "muted",
  errored: "destructive",
  active: "info",
  eval: "outline",
}

export function OutcomeChip({ outcome }: { outcome: Outcome }) {
  return <Badge variant={VARIANTS[outcome.kind]}>{outcome.label}</Badge>
}
