/** A queued or running batch's progress, a bar when the plan is known, else a count. */
import type { BatchSummary } from "@/lib/api/client"

export function BatchProgress({ progress }: { progress: BatchSummary["progress"] | undefined }) {
  if (!progress) return null
  if (progress.planned) {
    return <progress className="h-2 w-40" max={progress.planned} value={progress.recorded} aria-label="Progress" />
  }
  return <span className="text-muted-foreground">{`${progress.recorded} recorded`}</span>
}
