import { LayoutPanelLeft } from "lucide-react"
import { Button } from "@/components/ui/button"
import { applyPending, dismissPending } from "../assistant-layout/controller"
import { usePendingLayout } from "../assistant-layout/pending"

/**
 * Floats on the stage's top edge while a layout the assistant arranged is held,
 * because it would replace a surface in use. Always mounted so the live region
 * is in the page before its text arrives and screen readers announce it.
 */
export function LayoutReadyChip({ projectId }: { projectId: string }) {
  const pending = usePendingLayout(projectId)
  return (
    <div
      aria-live="polite"
      className="pointer-events-none absolute inset-x-0 top-1 z-raised flex justify-center"
    >
      {pending && (
        <div className="pointer-events-auto flex items-center gap-2 rounded-full border bg-popover py-1 pr-1 pl-3 text-xs text-popover-foreground shadow-(--shadow-overlay)">
          <LayoutPanelLeft aria-hidden className="size-3.5 text-primary" />
          <span>New layout ready</span>
          <Button size="xs" onClick={() => applyPending(projectId)}>
            Apply
          </Button>
          <Button size="xs" variant="ghost" onClick={() => dismissPending(projectId)}>
            Dismiss
          </Button>
        </div>
      )}
    </div>
  )
}
