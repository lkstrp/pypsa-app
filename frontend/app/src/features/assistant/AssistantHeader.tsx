import type { ReactNode } from "react"
import type { AssistantStatus } from "./thread"

/** The column's header row: the caller's `action`, right-aligned. The status phrase is only announced to screen readers. */
export function AssistantHeader({
  status,
  action,
}: {
  status?: AssistantStatus
  action?: ReactNode
}) {
  return (
    <div
      data-testid="assistant-header"
      className="flex h-9.5 shrink-0 items-center justify-end gap-1 pr-1.5 pl-3 text-ground-foreground"
    >
      {status && (
        <span aria-live="polite" data-testid="assistant-status" className="sr-only">
          {status.phrase}
        </span>
      )}
      {action}
    </div>
  )
}
