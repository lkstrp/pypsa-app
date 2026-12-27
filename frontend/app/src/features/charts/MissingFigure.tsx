/** The placeholder for a chart or table whose target is gone. */
import { ImageOff } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"

export function MissingFigure({
  reason,
  onRemove,
  noun = "figure",
}: {
  noun?: "figure" | "table"
  reason: string
  /** Deletes the pointer, absent where it cannot be edited. */
  onRemove: (() => void) | undefined
}) {
  return (
    <Empty variant="framed">
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <ImageOff />
        </EmptyMedia>
        <EmptyTitle>Missing {noun}</EmptyTitle>
        <EmptyDescription>{reason}</EmptyDescription>
      </EmptyHeader>
      {onRemove && (
        <EmptyContent>
          <Button type="button" variant="outline" size="sm" onClick={onRemove}>
            Remove {noun}
          </Button>
        </EmptyContent>
      )}
    </Empty>
  )
}
