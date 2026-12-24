import { Loader2 } from "lucide-react"
import type { ReactNode } from "react"
import { EmbedCard } from "@/components/embed-card"
import { RunStatusBadge } from "@/components/run-status"
import { Badge } from "@/components/ui/badge"
import { useTick } from "@/lib/use-tick"
import { cn } from "@/lib/utils"
import { openTab } from "@/workspace"
import { useWatch, type LiveItem } from "./live-work"

type MonitorItem = Extract<LiveItem, { kind: "monitor" }>

/** The line above the composer for live work, leading to its thread row or run tab. */
export function RunningLine({
  items,
  onReveal,
}: {
  items: LiveItem[]
  onReveal: (messageId: string, rowId: string) => void
}) {
  const [first] = items
  if (!first) return null
  const more = items.length - 1

  if (first.kind === "monitor") {
    return <MonitorLine key={first.rowId} item={first} more={more} onReveal={onReveal} />
  }
  return (
    <Line name={first.name} more={more} onClick={() => onReveal(first.messageId, first.rowId)}>
      <Badge size="sm" variant="info">
        Running
      </Badge>
    </Line>
  )
}

function MonitorLine({
  item: { monitor, messageId, rowId },
  more,
  onReveal,
}: {
  item: MonitorItem
  more: number
  onReveal: (messageId: string, rowId: string) => void
}) {
  useTick(true)
  const { status, cancelling, projectId, jobs, clock } = useWatch(monitor)

  let onClick: (() => void) | undefined
  if (messageId) onClick = () => onReveal(messageId, rowId)
  else if (projectId) {
    onClick = () => openTab({ kind: "run", runId: monitor.subject_id, projectId })
  }

  return (
    <Line name={monitor.name} more={more} onClick={onClick}>
      {status && <RunStatusBadge size="sm" status={status} cancelling={cancelling} />}
      <span className="ml-auto shrink-0 text-muted-foreground tabular-nums">
        {jobs ? `${jobs} · ${clock}` : clock}
      </span>
    </Line>
  )
}

/** Inert without `onClick`. */
function Line({
  name,
  more,
  onClick,
  children,
}: {
  name: string
  more: number
  onClick?: () => void
  children: ReactNode
}) {
  const content = (
    <>
      <Loader2 className="size-3.5 shrink-0 animate-spin text-info" aria-hidden />
      <span className="min-w-0 truncate font-medium">{name}</span>
      {children}
      {more > 0 && <span className="shrink-0 text-muted-foreground">+{more} more</span>}
    </>
  )
  const row = "flex w-full min-w-0 items-center gap-2 px-2.5 py-1.5 text-left text-xs"

  return (
    <EmbedCard data-slot="running-line" className="mb-1.5 overflow-hidden">
      {onClick ? (
        <button
          type="button"
          onClick={onClick}
          className={cn(
            row,
            "outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
          )}
        >
          {content}
        </button>
      ) : (
        <div className={row}>{content}</div>
      )}
    </EmbedCard>
  )
}
