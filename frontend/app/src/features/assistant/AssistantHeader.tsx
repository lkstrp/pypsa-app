import type { ReactNode } from "react"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import type { AssistantStatus } from "./thread"

/** The column's header row, only the status on a phone, whose bar holds the title. */
export function AssistantHeader({
  status,
  title,
  action,
}: {
  status?: AssistantStatus
  title?: ReactNode
  action?: ReactNode
}) {
  const isMobile = useIsMobile()
  const announcement = status && (
    <span aria-live="polite" data-testid="assistant-status" className="sr-only">
      {status.phrase}
    </span>
  )
  if (isMobile) return announcement ?? null
  return (
    <div
      data-testid="assistant-header"
      className="flex h-10.5 shrink-0 items-center gap-1.5 pr-2.5 pl-4 text-foreground"
    >
      {announcement}
      <div className="flex min-w-0 flex-1 items-center text-panel font-semibold">{title}</div>
      <div className="flex shrink-0 items-center gap-1">{action}</div>
    </div>
  )
}
