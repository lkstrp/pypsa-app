/** The placeholder for a chart whose target is gone. */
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
}: {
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
        <EmptyTitle>Missing figure</EmptyTitle>
        <EmptyDescription>{reason}</EmptyDescription>
      </EmptyHeader>
      {onRemove && (
        <EmptyContent>
          <Button type="button" variant="outline" size="sm" onClick={onRemove}>
            Remove figure
          </Button>
        </EmptyContent>
      )}
    </Empty>
  )
}
