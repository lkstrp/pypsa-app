import type { ReactNode } from "react"
import type { AssistantStatus } from "./thread"
import { StillLogo } from "./Logo"
import { ThinkingLogo } from "./ThinkingLogo"

/** The column's header row: logo, name, status phrase and the caller's `action`. */
export function AssistantHeader({
  status,
  action,
}: {
  status: AssistantStatus
  action?: ReactNode
}) {
  return (
    <div
      data-testid="assistant-header"
      className="flex h-11 shrink-0 items-center gap-2 px-3 text-ground-foreground"
    >
      {status.busy ? <ThinkingLogo thinking /> : <StillLogo thinking={false} />}
      <span className="text-panel font-medium">Assistant</span>
      <span
        aria-live="polite"
        data-testid="assistant-status"
        className="min-w-0 flex-1 truncate text-xs text-ground-muted"
      >
        {status.phrase}
      </span>
      {action}
    </div>
  )
}
