import type { Ref } from "react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from "@/components/ui/empty"

/** The state of a map with no layers, top-aligned; the add button only for an editor (`onAdd`). */
export function EmptyMap({
  onAdd,
  buttonRef,
}: {
  onAdd?(): void
  buttonRef?: Ref<HTMLButtonElement>
}) {
  return (
    <div className="absolute inset-0 pointer-events-none z-raised flex items-start justify-center p-4">
      {/* The legend card's surface, so the muted description never sits on map tiles. */}
      <Empty className="w-auto flex-none rounded-lg border border-solid border-border bg-popover p-4 text-popover-foreground ring-1 ring-foreground/10">
        <EmptyHeader>
          <EmptyTitle>No layers yet</EmptyTitle>
          <EmptyDescription>This map has nothing to draw yet</EmptyDescription>
        </EmptyHeader>
        {onAdd && (
          <EmptyContent>
            <Button
              ref={buttonRef}
              type="button"
              size="lg"
              className="pointer-events-auto max-md:h-11"
              onClick={onAdd}
            >
              Add a layer
            </Button>
          </EmptyContent>
        )}
      </Empty>
    </div>
  )
}
