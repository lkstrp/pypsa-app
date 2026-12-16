import { ChevronUp } from "lucide-react"
import { cn } from "@/lib/utils"

const FOCUS = "outline-none focus-visible:ring-2 focus-visible:ring-ring"

/** An earlier exchange folded to its ask and outcome; a click expands it. */
export function CollapsedExchange({
  ask,
  outcome,
  onExpand,
}: {
  ask: string
  outcome: string
  onExpand: () => void
}) {
  return (
    <button
      type="button"
      aria-expanded={false}
      onClick={onExpand}
      className={cn("flex w-full min-w-0 flex-col rounded-md text-left", FOCUS)}
    >
      <span className="truncate text-sm">{ask}</span>
      <span className="truncate text-xs text-muted-foreground">{outcome}</span>
    </button>
  )
}

/** The control above an expanded exchange's rows. */
export function CollapseControl({ onCollapse }: { onCollapse: () => void }) {
  return (
    <button
      type="button"
      aria-expanded={true}
      aria-label="Collapse exchange"
      onClick={onCollapse}
      className={cn(
        "flex items-center gap-1 self-start rounded-md text-xs text-muted-foreground hover:text-foreground",
        FOCUS,
      )}
    >
      <ChevronUp className="size-3.5" />
      Collapse
    </button>
  )
}
