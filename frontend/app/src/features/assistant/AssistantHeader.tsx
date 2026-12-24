import type { ReactNode } from "react"
import type { AssistantStatus } from "./thread"

/** The column's header row with `title` on the left and `action` on the right. */
export function AssistantHeader({
  status,
  title,
  action,
}: {
  status?: AssistantStatus
  title?: ReactNode
  action?: ReactNode
}) {
  return (
    <div
      data-testid="assistant-header"
      className="flex h-10.5 shrink-0 items-center gap-1.5 pr-2.5 pl-4 text-foreground"
    >
      {status && (
        <span aria-live="polite" data-testid="assistant-status" className="sr-only">
          {status.phrase}
        </span>
      )}
      <div className="flex min-w-0 flex-1 items-center text-panel font-semibold">{title}</div>
      <div className="flex shrink-0 items-center gap-1">{action}</div>
    </div>
  )
}
