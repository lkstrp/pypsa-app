import type { ReactNode } from "react"
import { WAITING_PHRASE, type AssistantStatus } from "./thread"
import { cn } from "@/lib/utils"
import { StillLogo } from "./Logo"
import { ThinkingLogo } from "./ThinkingLogo"

/** The column's header row: logo, name, status phrase and the caller's `action`. `statusSlot` replaces the dot and phrase. */
export function AssistantHeader({
  status,
  action,
  statusSlot,
}: {
  status: AssistantStatus
  action?: ReactNode
  statusSlot?: ReactNode
}) {
  return (
    <div
      data-testid="assistant-header"
      className="flex h-9.5 shrink-0 items-center gap-2 pr-1.5 pl-3 text-ground-foreground [&_[data-slot=logo]]:size-4 [&_[data-slot=thinking-logo]]:size-4"
    >
      {status.busy ? <ThinkingLogo thinking captioned={false} /> : <StillLogo thinking={false} />}
      <span className="text-panel font-semibold">Assistant</span>
      <span className="flex min-w-0 flex-1 items-center justify-end gap-1.25 pr-1.5 text-xs text-ground-muted">
        {statusSlot ?? (
          <>
            <span
              aria-hidden="true"
              className={cn(
                "size-1.5 shrink-0 rounded-full",
                status.busy || status.phrase === WAITING_PHRASE ? "bg-primary" : "bg-border",
              )}
            />
            <span aria-live="polite" data-testid="assistant-status" className="min-w-0 truncate">
              {status.phrase}
            </span>
          </>
        )}
      </span>
      {action}
    </div>
  )
}
