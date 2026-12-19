import type { ComponentType } from "react"
import { ChevronDown, FileQuestion, TriangleAlert } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { ApiError, NetworkError, type RequestFailure } from "@/lib/api/errors"

type PaneStateProps =
  | {
      kind: "missing"
      /** The surface kind's label, lower-cased. */
      noun: string
      /** The surface's token, shown under the title. */
      token?: string
      icon?: ComponentType<{ className?: string }>
      onClose: () => void
    }
  | { kind: "error"; noun: string; error: RequestFailure; onRetry: () => void }

/** A request that never got an answer, dropped or timed out. */
function isUnanswered(error: RequestFailure): boolean {
  if (error instanceof NetworkError) return true
  if (error instanceof DOMException)
    return error.name === "TimeoutError" || error.name === "AbortError"
  return error instanceof ApiError && (error.status === 408 || error.status === 504)
}

/** What a pane shows for a surface that is gone or failed to load. */
export function PaneState(props: PaneStateProps) {
  if (props.kind === "missing") {
    const Icon = props.icon ?? FileQuestion
    return (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyMedia variant="icon-pane">
            <Icon />
          </EmptyMedia>
          <EmptyTitle>{`This ${props.noun} no longer exists`}</EmptyTitle>
          <EmptyDescription>
            <span className="font-mono text-xs">{props.token}</span>
          </EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" onClick={props.onClose}>
            Close tab
          </Button>
        </EmptyContent>
      </Empty>
    )
  }
  const message = props.error.message
  return (
    <Empty className="h-full border-0">
      <EmptyHeader>
        <EmptyMedia variant="icon-destructive">
          <TriangleAlert />
        </EmptyMedia>
        <EmptyTitle>{`Could not load this ${props.noun}`}</EmptyTitle>
        <EmptyDescription>
          {isUnanswered(props.error)
            ? "The server did not answer in time. Your layout is safe."
            : "The server returned an error. Your layout is safe."}
        </EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <Collapsible className="flex flex-col items-center gap-2">
          <div className="flex items-center gap-2">
            <Button variant="outline" onClick={props.onRetry}>
              Retry
            </Button>
            <CollapsibleTrigger render={<Button variant="muted" size="sm" />}>
              Details
              <ChevronDown className="size-3" />
            </CollapsibleTrigger>
          </div>
          <CollapsibleContent className="text-xs text-muted-foreground">
            {message}
          </CollapsibleContent>
        </Collapsible>
      </EmptyContent>
    </Empty>
  )
}
